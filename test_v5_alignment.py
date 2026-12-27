"""V5 regressions for the shared proton mask and imported STS classes."""
import copy
from unittest.mock import patch
from rdkit import Chem
import postprocess as pp


def test_legacy_classes():
    rows, mols = [], {}
    for key, smiles in [('ketone', 'CC(=O)C'), ('ester', 'CC(=O)OC'),
                        ('acid', 'CC(=O)O'), ('halide', 'CCCl')]:
        mols[key] = Chem.AddHs(Chem.MolFromSmiles(smiles))
        rows.append(dict(candidate=key, signal='C2', atoms='2', heavy_atom='None',
                         carbon_type='sp3-CH2/CH/C' if key=='halide' else 'X-C=O'))
    original = copy.deepcopy(rows)
    fixed, changes = pp.reconcile_sts_mapping(rows, mols)
    assert rows == original and len(changes) == 3
    assert [r['carbon_type'] for r in fixed[:3]] == ['C=O','X-C=O','COOH']
    assert fixed[3]['heavy_atom'] == 'C-Cl'
    assert not pp.reconcile_sts_mapping(fixed, mols)[1]


def test_shared_mask():
    mol = Chem.AddHs(Chem.MolFromSmiles('CO'))
    idx = next(h.GetIdx()+1 for h in mol.GetAtomWithIdx(1).GetNeighbors() if h.GetSymbol()=='H')
    geom = [(a.GetSymbol(),0,0,0) for a in mol.GetAtoms()]
    src = {m:{c:[dict(signal='OH',nucleus='H',atoms=str(idx if c=='a' else 3)),
                 dict(signal='C1',nucleus='C',atoms='1')] for c in ('a','b')}
           for m in ('NMR_fast','NMR_acc')}
    for cfg,expected in [({}, ['OH']), ({'exclude_exchangeable_h':False}, [])]:
        data = copy.deepcopy(src)
        with patch.object(pp,'phenol_contacts',return_value={idx:dict(occupancy=1.0)}):
            state = pp.handle_exchangeable_protons(cfg,data,{'a':geom,'b':geom},{'a':mol,'b':mol})
        assert state['excluded_signals']==expected
        assert all(len(v)==2-len(expected) for x in data.values() for v in x.values())


if __name__ == '__main__':
    test_legacy_classes()
    test_shared_mask()
    print('PASS topology and exchangeable H mask')
