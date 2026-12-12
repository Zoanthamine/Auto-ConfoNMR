"""Regressions for E/Z geometries and conservative cross-candidate numbering."""

import json
from xml.etree import ElementTree

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem, rdCIPLabeler, rdDetermineBonds

import isomer_align
import stereo_enum


def test_ch2_suffix_follows_shielding_rank_in_each_candidate():
    mol = Chem.AddHs(Chem.MolFromSmiles('CCC'))
    mols = {'a': mol, 'b': mol}
    groups = isomer_align.hydrogen_groups(mol)
    left, right = (group['atoms'][0] for group in groups if group['carbon'] == 2)
    assignments = [{'candidate': cid, 'signal': 'C8', 'nucleus': 'C', 'atoms': '2'} for cid in mols]
    weighted = {('a', left): 24.0, ('a', right): 25.0, ('b', left): 25.0, ('b', right): 24.0}
    base = isomer_align.align_candidates(mols)
    aligned = isomer_align.with_shift_labels(mols, base, (assignments, weighted))
    assert aligned['shift_labels'] == {'C2-Ha': {'a': left, 'b': right}, 'C2-Hb': {'a': right, 'b': left}}
    assert sum('C2-' in name for name, _ in isomer_align.aligned_pairs(aligned)) == 5
    assert {'C1-Me', 'C2-Ha', 'C2-Hb', 'C3-Me'} == set(aligned['model_hydrogen_labels'])

    from model_numbering import normalize_shifts
    experiment = [{'signal': 'paper-8a', 'nucleus': 'H', 'ppm': '1.2'},
                  {'signal': 'paper-8b', 'nucleus': 'H', 'ppm': '1.8'}]
    assignments = [{'candidate': cid, 'signal': peak['signal'], 'atoms': str(atom)}
                   for cid in mols for peak, atom in zip(experiment, (left,right))]
    normalized, mapped, _, layout = normalize_shifts(experiment, assignments, mols, weighted)
    assert [row['signal'] for row in normalized] == ['C2-Hb','C2-Ha']
    # 用户口径（m00751/m00765）：评分按位移高低对正（Ha↔Ha），mapped 原子＝位移秩原子（与 shift_labels 一致）。
    assert {(r['candidate'],r['signal']):int(r['atoms']) for r in mapped} == {
        ('a','C2-Ha'):left, ('a','C2-Hb'):right, ('b','C2-Ha'):right, ('b','C2-Hb'):left}
    assert {(r['candidate'],r['signal']):int(r['atoms']) for r in mapped} == {
        (cid,label):atom for label,per in aligned['shift_labels'].items() for cid,atom in per.items()}
    # 候选 a 输入物理归属（8a→left、8b→right）与位移秩交叉：记录交叉，评分已按高低对正（非物理指认）。
    assert {(c['candidate'],c['label']) for c in layout['ch2_crossings']} == {('a','C2-Ha'),('a','C2-Hb')}
    # 原始物理归属另存供 ch2_shift_audit 对照，不被位移秩覆盖。
    assert {(r['candidate'],r['signal']):int(r['atoms']) for r in layout['original_assignments']} == {
        ('a','C2-Ha'):right, ('a','C2-Hb'):left, ('b','C2-Ha'):right, ('b','C2-Hb'):left}
    assert layout['scoring_basis'] == 'shift_rank_high_low'


def test_unresolved_ch2_hydrogens_stay_in_aligned_table():
    """A1：平局/缺屏蔽的非对映异位 CH2 不得被静默移出 J/NOE 对齐表，应保留原标号并标记未解析。"""
    from rdkit.Chem import AllChem
    mol = Chem.AddHs(Chem.MolFromSmiles('CC[C@H](Cl)C'))
    assert AllChem.EmbedMolecule(mol, randomSeed=0xf00d) == 0
    mols = {'a': mol, 'b': mol}
    groups = isomer_align.hydrogen_groups(mol)
    base = isomer_align.align_candidates(mols)
    generic = {tuple(g['atoms']) for row in base['aligned_groups'] for g in row['by_candidate'].values()}
    # 选一个两氢确实进入通用对齐表的非对映异位 CH2（需要 3D 构象区分异侧）。
    target = next(c for c in {g['carbon'] for g in groups if g['carbon'] is not None}
                  if sum(1 for g in groups if g['carbon'] == c and g['kind'] == 'H') == 2
                  and all((g['atoms'][0],) in generic for g in groups if g['carbon'] == c and g['kind'] == 'H'))
    left, right = [g['atoms'][0] for g in groups if g['carbon'] == target and g['kind'] == 'H']
    assignments = [{'candidate': cid, 'signal': 'C8', 'nucleus': 'C', 'atoms': str(target)} for cid in mols]
    weighted = {('a', left): 24.0, ('a', right): 25.0, ('b', left): 25.0, ('b', right): 25.0}
    aligned = isomer_align.with_shift_labels(mols, base, (assignments, weighted))
    assert f'C{target}' in aligned['unresolved_ch2']
    touched = [row for row in aligned['aligned_groups']
               if any(set(g['atoms']) & {left, right} for g in row['by_candidate'].values())]
    assert touched, '未解析 CH2 的氢被静默移出 J/NOE 对齐表'


@pytest.mark.parametrize('smiles,stereogenic,ring_size', [
    ('CC=CC', True, None),
    ('C/C=C/C(Cl)Br', True, None),
    ('CC=O', False, None),
    ('CC=C', False, None),
    ('CC(C)=CC', False, None),
    ('CC=N', False, None),
    ('CC=NC', False, None),
    ('CC=C=CC', False, None),
    ('C1=CCCCC1', False, 6),
    ('C1=CCCCCC1', False, 7),
    ('C1=CCCCCCC1', True, 8),
])
def test_double_bond_eligibility(smiles, stereogenic, ring_size):
    mol = Chem.MolFromSmiles(smiles)
    bonds = stereo_enum.double_bonds(mol)
    assert len(bonds) == smiles.count('=')
    for item in bonds:
        bond = mol.GetBondWithIdx(item['bond_idx'])
        assert item['atoms'] == sorted([bond.GetBeginAtomIdx()+1, bond.GetEndAtomIdx()+1])
        assert item['is_stereogenic'] is stereogenic
        assert item['ring_size'] == ring_size
        assert item['in_ring'] is (ring_size is not None)


@pytest.mark.parametrize('smiles,pair', [
    ('CC=CC', [2, 3]),
    ('CC(Cl)=C(Br)C', [2, 4]),
    ('C1=CCCCCCC1', [1, 2]),
])
def test_ez_only_enumeration_produces_both_3d_geometries(smiles, pair):
    result = stereo_enum.enumerate_diastereomers(smiles, suspect_double_bonds=[pair[::-1], pair])
    assert not result['filtered_strained']
    variants = result['variants']
    assert len(variants) == len({v['smiles'] for v in variants}) == 2
    assert [v['label'] for v in variants] == [f'{pair[0]}-{pair[1]}E', f'{pair[0]}-{pair[1]}Z']
    for variant, expected in zip(variants, ('E', 'Z')):
        assert variant['double_bonds'] == [{'atoms': pair, 'stereo': expected}]
        assert variant['formal_charge'] == 0
        stereo_enum.validate_candidate_blocks(variant['id'], variant['pdb_text'], variant['sdf_text'], 0)
        sdf = Chem.MolFromMolBlock(variant['sdf_text'].split('$$$$')[0], removeHs=False)
        pdb = Chem.MolFromPDBBlock(variant['pdb_text'], removeHs=False)
        a, b = (i-1 for i in pair)
        for mol in (sdf, pdb):
            assert mol.GetConformer().Is3D()
            Chem.RemoveStereochemistry(mol)
            Chem.AssignStereochemistryFrom3D(mol)
            rdCIPLabeler.AssignCIPLabels(mol)
            assert mol.GetBondBetweenAtoms(a, b).GetProp('_CIPCode') == expected
        drawing = ElementTree.fromstring(variant['svg'])
        assert {e.get('class') for e in drawing.findall('{*}ellipse')} == {f'atom-{a}', f'atom-{b}'}


def test_joint_enumeration_preserves_unselected_tetrahedral_and_ez_stereo():
    result = stereo_enum.enumerate_diastereomers('CC(O)C=CC', [2], suspect_double_bonds=[[4, 5]])
    assert not result['filtered_strained']
    assert {v['label'] for v in result['variants']} == {'2R,4-5E', '2S,4-5E', '2R,4-5Z', '2S,4-5Z'}
    assert len({v['smiles'] for v in result['variants']}) == 4
    paired = stereo_enum.enumerate_diastereomers(
        'C/C=C/[C@H](O)C=CCC', suspect_double_bonds=[[6, 7]])['variants']
    assert len(paired) == 2
    assert paired[0]['label'].split(',')[:2] == paired[1]['label'].split(',')[:2]
    assert paired[0]['label'].split(',')[1] == '2-3E'
    assert {v['label'].split(',')[-1] for v in paired} == {'6-7E', '6-7Z'}


def test_ez_coordinates_are_validated_independently_of_stored_stereo(monkeypatch):
    variants = stereo_enum.enumerate_diastereomers('CC=CC', suspect_double_bonds=[[2, 3]])['variants']
    conformers = [Chem.MolFromMolBlock(v['sdf_text'].split('$$$$')[0], removeHs=False).GetConformer()
                  for v in variants]

    def use_opposite_geometry(mol):
        stereo = mol.GetBondBetweenAtoms(1, 2).GetStereo()
        opposite = 1 if stereo in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOTRANS) else 0
        mol.RemoveAllConformers()
        mol.AddConformer(conformers[opposite], assignId=True)
        return 'fixture', 0.0

    monkeypatch.setattr(stereo_enum, '_optimize', use_opposite_geometry)
    result = stereo_enum.enumerate_diastereomers('CC=CC', suspect_double_bonds=[[2, 3]])
    assert result['variants'] == []
    assert {v['reason'] for v in result['filtered_strained']} == {'3D 构型与预期 E/Z 不符，双键 2–3'}


@pytest.mark.parametrize('smiles,pairs', [
    ('CC=O', [[2, 3]]), ('CC=C', [[2, 3]]), ('C1=CCCCC1', [[1, 2]]),
    ('CC=CC', [[1, 2]]), ('CC=CC', [[2, 9]]), ('CC=CC', [[2, 2]]),
    ('CC=CC', [[2.2, 3]]), ('CC=CC', {'2': 3}), ('CC=CC', [[2]]),
])
def test_invalid_ez_pairs_raise(smiles, pairs):
    with pytest.raises(ValueError, match='双键'):
        stereo_enum.enumerate_diastereomers(smiles, suspect_double_bonds=pairs)


def test_ez_and_linked_centres_share_the_variant_limit():
    with pytest.raises(ValueError, match='翻转组合数 4 超过上限 3'):
        stereo_enum.enumerate_diastereomers(
            'CC(O)C(O)C=CC', linked_groups=[[2, 4]], suspect_double_bonds=[[6, 7]], max_variants=3)
    variants = stereo_enum.enumerate_diastereomers(
        'CC(O)C(O)C=CC', linked_groups=[[2, 4]], suspect_double_bonds=[[6, 7]], max_variants=4)['variants']
    assert [v['flipped_groups'] for v in variants] == [[], [[2, 4]], [], [[2, 4]]]


def test_custom_candidate_has_its_own_numbered_drawing_and_table():
    variant = stereo_enum.prepare_custom_candidate('regio_B', 'C/C=C/CO')['variant']
    assert ElementTree.fromstring(variant['svg']).get('width') == '280px'
    numbered = ElementTree.fromstring(variant['numbered_svg'])
    assert (numbered.get('width'), numbered.get('height')) == ('520px', '360px')
    assert any(node.get('class') == 'note' for node in numbered)
    assert [row['orig'] for row in variant['ch_table']] == [1, 2, 3, 4, 5]
    assert [len(row['hs']) for row in variant['ch_table']] == [3, 1, 1, 2, 1]
    bond, = variant['double_bonds']
    assert (bond['atoms'], bond['stereo'], bond['is_stereogenic']) == ([2, 3], 'E', True)
    same = stereo_enum.prepare_custom_candidate('same', r'C/C=C\CO')['variant']
    other = stereo_enum.prepare_custom_candidate('other', 'CC=C(O)C')['variant']
    assert same['topology_smiles'] == variant['topology_smiles']
    assert other['topology_smiles'] != variant['topology_smiles']


def test_hydrogen_groups_keep_methylenes_and_heteroatom_hydrogens_separate():
    mol = stereo_enum.load_structure('CC(O)CC=C')
    groups = isomer_align.hydrogen_groups(mol)
    assert groups[0] == {'atoms': [7, 8, 9], 'carbon': 1, 'parent': 1,
                         'kind': 'methyl_3H', 'label': 'C1_Me(H7,8,9)'}
    assert [g['label'] for g in groups if g['parent'] == 4] == ['H12(C4)', 'H13(C4)']
    assert [g['label'] for g in groups if g['parent'] == 6] == ['H15(C6)', 'H16(C6)']
    assert next(g for g in groups if g['parent'] == 3)['label'] == 'H11(O3)'
    assert isomer_align.bond_distance(mol, [7, 8, 9], [12, 13]) == 4
    assert isomer_align.bond_distance(mol, [7, 8], [8, 9]) == 0
    split = stereo_enum.load_structure('CO.O')
    assert isomer_align.bond_distance(split, [1], [3]) is None
    with pytest.raises(ValueError, match='1-based'):
        isomer_align.bond_distance(split, [0], [3])


def test_candidate_loader_prefers_matching_structure_and_can_perceive_xyz(tmp_path, monkeypatch):
    variant = stereo_enum.prepare_custom_candidate('a', 'C/C=C/C')['variant']
    block = variant['sdf_text']
    mol = Chem.MolFromMolBlock(block.split('$$$$')[0], removeHs=False)
    geometry = [(atom.GetSymbol(), *mol.GetConformer().GetAtomPosition(atom.GetIdx()))
                for atom in mol.GetAtoms()]
    sdf = tmp_path / 'input.sdf'
    sdf.write_text(block, encoding='utf8')
    for input_path in (sdf, tmp_path / 'input.pdb'):
        found = isomer_align.load_candidate_mol(tmp_path, 'a', geometry, input_path)
        assert Chem.MolToSmiles(Chem.RemoveHs(found)) == 'C/C=C/C'
    with pytest.raises(ValueError, match='原子数及元素序列'):
        isomer_align.load_candidate_mol(tmp_path, 'a', geometry[::-1], sdf)
    with pytest.raises(ValueError, match='原子数及元素序列'):
        isomer_align.load_candidate_mol(tmp_path, 'a', geometry[:-1], sdf)
    found = isomer_align.load_candidate_mol(tmp_path, 'a', geometry)
    assert found.GetBondBetweenAtoms(1, 2).GetBondType() == Chem.BondType.DOUBLE

    def no_bond_orders(*args, **kwargs):
        raise ValueError('no valence assignment')

    monkeypatch.setattr(rdDetermineBonds, 'DetermineBonds', no_bond_orders)
    found = isomer_align.load_candidate_mol(tmp_path, 'a', geometry)
    assert found.GetBondBetweenAtoms(1, 2).GetBondType() == Chem.BondType.SINGLE
    assert isomer_align.bond_distance(found, [1], [4]) == 3


def test_candidate_loader_uses_mol2_when_no_matching_sdf(tmp_path):
    sampling = tmp_path / 'a' / 'sampling'
    sampling.mkdir(parents=True)
    (sampling / 'molecule.mol2').write_text(
        '@<TRIPOS>MOLECULE\nethyne\n4 3 0 0 0\nSMALL\nNO_CHARGES\n\n'
        '@<TRIPOS>ATOM\n'
        '1 C1 0 0 0 C.1\n2 C2 1.20 0 0 C.1\n3 H1 -1.08 0 0 H\n4 H2 2.28 0 0 H\n'
        '@<TRIPOS>BOND\n1 1 2 3\n2 1 3 1\n3 2 4 1\n', encoding='utf8')
    geometry = [('C', 0, 0, 0), ('C', 1.20, 0, 0), ('H', -1.08, 0, 0), ('H', 2.28, 0, 0)]
    mol = isomer_align.load_candidate_mol(tmp_path, 'a', geometry)
    assert mol.GetBondBetweenAtoms(0, 1).GetBondType() == Chem.BondType.TRIPLE
    assert [g['label'] for g in isomer_align.hydrogen_groups(mol)] == ['H3(C1)', 'H4(C2)']


@pytest.mark.parametrize('pdb_available', [False, True])
def test_invalid_mol2_falls_back_to_pdb_or_geometry(tmp_path, monkeypatch, pdb_available):
    geometry = [('C', 0, 0, 0), ('C', 1.20, 0, 0), ('H', -1.08, 0, 0), ('H', 2.28, 0, 0)]
    sampling = tmp_path/'a'/'sampling'
    sampling.mkdir(parents=True)
    (sampling/'molecule.mol2').write_text('invalid MOL2', encoding='utf-8')
    monkeypatch.setattr(Chem, 'MolFromMol2File', lambda *args, **kwargs: None)
    source = tmp_path/'input.pdb'
    if pdb_available:
        source.write_text(Chem.MolToPDBBlock(isomer_align.rdkit_mol(geometry)), encoding='utf-8')
        monkeypatch.setattr(isomer_align, 'rdkit_mol', lambda *args, **kwargs: None)
    mol = isomer_align.load_candidate_mol(tmp_path, 'a', geometry, source)
    assert isomer_align.bond_distance(mol, [3], [4]) == 3


def test_same_order_matches_swapped_ch2_hydrogens_by_local_geometry():
    from noe import pair_distance

    a = stereo_enum.load_structure('C[C@H](O)CC')
    assert AllChem.EmbedMolecule(a, randomSeed=42) == 0
    b = Chem.Mol(a)
    conf = b.GetConformer()
    h1, h2 = [h.GetIdx() for h in b.GetAtomWithIdx(3).GetNeighbors() if h.GetAtomicNum() == 1]
    p1, p2 = conf.GetAtomPosition(h1), conf.GetAtomPosition(h2)
    conf.SetAtomPosition(h1, p2)
    conf.SetAtomPosition(h2, p1)
    alignment = isomer_align.align_candidates({'a': a, 'b': b})
    assert alignment['same_atom_order']
    mapped = {tuple(row['by_candidate']['a']['atoms']): row['by_candidate']['b']['atoms']
              for row in alignment['aligned_groups']}
    assert mapped[h1+1,] == [h2+1]
    assert mapped[h2+1,] == [h1+1]
    distances = []
    for mol, hydrogen in ((a, [h1+1]), (b, mapped[h1+1,]), (b, [h1+1])):
        geometry = [(atom.GetSymbol(), *mol.GetConformer().GetAtomPosition(atom.GetIdx()))
                    for atom in mol.GetAtoms()]
        distances.append(pair_distance([{'geometry': geometry, 'weight': 1.}], hydrogen, [3])['r_eff_angstrom'])
    assert distances[0] == pytest.approx(distances[1])
    assert distances[0] != pytest.approx(distances[2])

    b.RemoveAllConformers()
    alignment = isomer_align.align_candidates({'a': a, 'b': b})
    assert [g['atoms'] for g in alignment['unaligned_by_candidate']['b']] == [[h1+1], [h2+1]]


def test_ez_only_keeps_unselected_unspecified_chiral_center_fixed():
    result = stereo_enum.enumerate_diastereomers('C[C@H](O)CC(O)C=CC', suspect_double_bonds=[[7, 8]])
    assert {v['double_bonds'][0]['stereo'] for v in result['variants']} == {'E', 'Z'}
    assert len({v['label'].split(',')[1] for v in result['variants']}) == 1


def test_same_order_ignores_both_ez_and_tetrahedral_stereo():
    a = stereo_enum.load_structure('C[C@H](O)/C=C/C')
    b = stereo_enum.load_structure(r'C[C@@H](O)/C=C\C')
    aligned = isomer_align.align_candidates({'a': a, 'b': b})
    assert aligned['relation'] == 'same_topology_same_order'
    assert aligned['isomorphic'] and aligned['same_atom_order']
    assert aligned['unaligned_by_candidate'] == {'a': [], 'b': []}
    assert [row['by_candidate']['a'] for row in aligned['aligned_groups']] == isomer_align.hydrogen_groups(a)
    assert all(row['by_candidate']['a'] == row['by_candidate']['b'] for row in aligned['aligned_groups'])


def test_reordered_isomers_remap_methyl_and_single_hydrogens_only_when_unique():
    a = stereo_enum.load_structure('C[C@H](O)C/C=C/C')
    b = stereo_enum.load_structure(r'C[C@@H](O)C/C=C\C')
    permutation = list(reversed(range(b.GetNumAtoms())))
    b = Chem.RenumberAtoms(b, permutation)
    aligned = isomer_align.align_candidates({'a': a, 'b': b})
    assert aligned['relation'] == 'same_topology_reordered'
    assert aligned['isomorphic'] and not aligned['same_atom_order']
    assert len(aligned['aligned_groups']) == 6
    for row in aligned['aligned_groups']:
        one, two = row['by_candidate']['a'], row['by_candidate']['b']
        assert one['atoms'] != two['atoms']
        assert two['parent'] == permutation.index(one['parent']-1)+1
        assert two['atoms'] == sorted(permutation.index(a-1)+1 for a in one['atoms'])
    for cid, parent in [('a', 4), ('b', permutation.index(3)+1)]:
        assert [g['parent'] for g in aligned['unaligned_by_candidate'][cid]] == [parent, parent]


def test_reordering_cannot_resolve_symmetry_equivalent_ends_of_propane():
    a = stereo_enum.load_structure('CCC')
    b = Chem.RenumberAtoms(a, list(reversed(range(a.GetNumAtoms()))))
    aligned = isomer_align.align_candidates({'a': a, 'b': b})
    assert aligned['relation'] == 'same_topology_reordered'
    assert aligned['aligned_groups'] == []
    assert aligned['unaligned_by_candidate']['a'] == isomer_align.hydrogen_groups(a)


def test_regioisomer_alignment_preserves_only_a_unique_common_carbon():
    a = stereo_enum.load_structure('COc1c(F)c(Cl)c(Br)cc1')
    b = stereo_enum.load_structure('COc1cc(F)c(Cl)c(Br)c1')
    aligned = isomer_align.align_candidates({'a': a, 'b': b})
    assert aligned['relation'] == 'regioisomer_mcs_partial'
    assert not aligned['isomorphic'] and not aligned['same_atom_order']
    row, = aligned['aligned_groups']
    assert [g['label'] for g in row['by_candidate'].values()] == ['H15(C10)', 'H16(C11)']
    assert '母碳' in aligned['note']
    assert {g['label'] for g in aligned['unaligned_by_candidate']['a']} == {'C1_Me(H12,13,14)', 'H16(C11)'}
    assert {g['label'] for g in aligned['unaligned_by_candidate']['b']} == {'C1_Me(H12,13,14)', 'H15(C4)'}
    json.dumps(aligned)


def test_insufficient_common_graph_never_falls_back_to_equal_atom_numbers():
    mols = {cid: stereo_enum.load_structure(smiles) for cid, smiles in [('a', 'CCO'), ('b', 'COC')]}
    aligned = isomer_align.align_candidates(mols)
    assert aligned['relation'] == 'regioisomer_unaligned'
    assert aligned['aligned_groups'] == []
    assert aligned['unaligned_by_candidate'] == {cid: isomer_align.hydrogen_groups(m) for cid, m in mols.items()}


def test_explicit_assignments_override_mcs_and_keep_pair_endpoints(tmp_path):
    mols = {cid: stereo_enum.load_structure(smiles) for cid, smiles in [
        ('a', 'COc1c(F)c(Cl)c(Br)cc1'), ('b', 'COc1cc(F)c(Cl)c(Br)c1')]}
    assignments = tmp_path / 'assignments.csv'
    assignments.write_text('candidate,signal,atoms\na,H3,16\nb,H3,15\na,partial,15\n', encoding='utf8')
    pairs = {('a', 'J3'): {'atoms_a': [16], 'atoms_b': [15]},
             ('b', 'J3'): {'atoms_a': [15], 'atoms_b': [16]}}
    aligned = isomer_align.align_candidates(mols, assignments, pairs)
    assert aligned['relation'] == 'explicit_signal_aligned' and not aligned['isomorphic']
    assert aligned['aligned_groups'] == [
        {'signal': 'H3', 'kind': 'atoms', 'nucleus': 'H',
         'by_candidate': {'a': {'atoms': [16]}, 'b': {'atoms': [15]}}},
        {'signal': 'J3', 'kind': 'pair', 'nucleus': 'H',
         'by_candidate': {'a': pairs[('a', 'J3')], 'b': pairs[('b', 'J3')]}}]
    assert all([g['kind'] for g in gs] == ['methyl_3H'] for gs in aligned['unaligned_by_candidate'].values())
    assert isomer_align.align_candidates({'a': mols['a'], 'b': mols['a']}, assignments)['isomorphic']


def test_per_method_ch2_ranking_uses_each_methods_own_shieldings():
    """ch2_pairing='shift_rank' ranks CH2 Ha/Hb independently per NMR method."""
    from model_numbering import normalize_shifts

    mol = Chem.AddHs(Chem.MolFromSmiles('CCC'))
    mols = {'a': mol, 'b': mol}
    groups = isomer_align.hydrogen_groups(mol)
    left, right = (group['atoms'][0] for group in groups if group['carbon'] == 2)
    experiment = [{'signal': 'H2a', 'nucleus': 'H', 'ppm': '1.8'},
                  {'signal': 'H2b', 'nucleus': 'H', 'ppm': '1.2'}]
    assignments = [{'candidate': cid, 'signal': peak['signal'], 'atoms': str(atom)}
                   for cid in mols for peak, atom in zip(experiment, (left, right))]
    w01 = {('a', left): 25.5, ('a', right): 24.0, ('b', left): 24.0, ('b', right): 25.0}
    w02 = {('a', left): 24.0, ('a', right): 25.0, ('b', left): 25.0, ('b', right): 24.0}
    normalized, mapped, _, layout = normalize_shifts(
        experiment, assignments, mols, w02,
        mode='shift_rank',
        weighting_by_method={'01': w01, '02': w02},
    )
    assert [row['signal'] for row in normalized] == ['C2-Ha', 'C2-Hb']
    m01_atoms = {(r['candidate'], r['signal']): int(r['atoms']) for r in layout['assignments_by_method']['01']}
    m02_atoms = {(r['candidate'], r['signal']): int(r['atoms']) for r in layout['assignments_by_method']['02']}
    assert m01_atoms == {('a', 'C2-Ha'): right, ('a', 'C2-Hb'): left, ('b', 'C2-Ha'): left, ('b', 'C2-Hb'): right}
    assert m02_atoms == {('a', 'C2-Ha'): left, ('a', 'C2-Hb'): right, ('b', 'C2-Ha'): right, ('b', 'C2-Hb'): left}
    assert {(r['candidate'], r['signal']): int(r['atoms']) for r in mapped} == m02_atoms
    assert layout['per_method_shift_rank'] is True
    assert layout['ch2_site_meta']['C2']['cross_method_disagreement'] is True
    assert layout['ch2_site_meta']['C2']['confidence'] == 'low'


def test_locked_ch2_sites_and_strict_assigned_preserve_physical_atoms():
    """Both strict_assigned mode and site locks (locked_carbons / ch2_lock) prevent shift-rank swaps."""
    from model_numbering import normalize_shifts

    mol = Chem.AddHs(Chem.MolFromSmiles('CCC'))
    mols = {'a': mol, 'b': mol}
    groups = isomer_align.hydrogen_groups(mol)
    left, right = (group['atoms'][0] for group in groups if group['carbon'] == 2)
    experiment = [{'signal': 'H2a', 'nucleus': 'H', 'ppm': '1.8'},
                  {'signal': 'H2b', 'nucleus': 'H', 'ppm': '1.2'}]
    base_assign = [{'candidate': cid, 'signal': peak['signal'], 'atoms': str(atom)}
                   for cid in mols for peak, atom in zip(experiment, (right, left))]
    weighted = {('a', left): 24.0, ('a', right): 25.0, ('b', left): 24.0, ('b', right): 25.0}

    # Global strict_assigned preserves physical assignment even when high ppm contradicts high shift.
    _, mapped_strict, _, layout_strict = normalize_shifts(
        experiment, base_assign, mols, weighted, mode='strict_assigned',
        weighting_by_method={'01': weighted, '02': weighted},
    )
    assert layout_strict['scoring_basis'] == 'strict_assigned'
    assert {(r['candidate'], r['signal']): int(r['atoms']) for r in mapped_strict} == {
        ('a', 'C2-Ha'): right, ('a', 'C2-Hb'): left, ('b', 'C2-Ha'): right, ('b', 'C2-Hb'): left}
    assert layout_strict['ch2_crossings'] == []

    # Per-site lock via ch2_lock column in assignments also locks C2 under shift_rank mode.
    csv_locked = [dict(r, ch2_lock='true' if (r['candidate'] == 'a' and r['signal'] == 'H2a') else '')
                  for r in base_assign]
    _, mapped_lock, _, layout_lock = normalize_shifts(
        experiment, csv_locked, mols, weighted, mode='shift_rank',
        weighting_by_method={'01': weighted, '02': weighted},
    )
    assert layout_lock['locked_ch2_carbons'] == [2]
    assert {(r['candidate'], r['signal']): int(r['atoms']) for r in mapped_lock} == {
        ('a', 'C2-Ha'): right, ('a', 'C2-Hb'): left, ('b', 'C2-Ha'): right, ('b', 'C2-Hb'): left}
    assert layout_lock['ch2_site_meta']['C2']['confidence'] == 'locked'


def test_load_candidate_mol_handles_non_ascii_directories(tmp_path):
    from rdkit.Chem import rdDetermineBonds
    sampling = tmp_path / '过程文件' / 'a' / 'sampling'
    sampling.mkdir(parents=True)
    (sampling / 'molecule.mol2').write_text(
        '@<TRIPOS>MOLECULE\nethyne\n4 3 0 0 0\nSMALL\nNO_CHARGES\n\n'
        '@<TRIPOS>ATOM\n'
        '1 C1 0 0 0 C.1\n2 C2 1.20 0 0 C.1\n3 H1 -1.08 0 0 H\n4 H2 2.28 0 0 H\n'
        '@<TRIPOS>BOND\n1 1 2 3\n2 1 3 1\n3 2 4 1\n', encoding='utf8')
    geometry = [('C', 0, 0, 0), ('C', 1.20, 0, 0), ('H', -1.08, 0, 0), ('H', 2.28, 0, 0)]
    mol = isomer_align.load_candidate_mol(tmp_path / '过程文件', 'a', geometry)
    assert mol.GetBondBetweenAtoms(0, 1).GetBondType() == Chem.BondType.TRIPLE
    # Also ensure SDF loading works inside non-ASCII directory
    sdf_dir = tmp_path / '计算化学' / 'inputs'
    sdf_dir.mkdir(parents=True)
    sdf = sdf_dir / 'a.sdf'
    sdf.write_text(Chem.MolToMolBlock(mol) + '\n$$$$\n', encoding='utf-8')
    loaded_sdf = isomer_align.read_rdkit_mol(sdf)
    assert loaded_sdf is not None and loaded_sdf.GetBondBetweenAtoms(0, 1).GetBondType() == Chem.BondType.TRIPLE
