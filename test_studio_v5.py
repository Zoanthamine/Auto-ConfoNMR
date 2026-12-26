"""Offline regression for the Studio export, ZIP reader and project importer."""
import base64
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import project_console as pc
import web_studio as ui


def test_studio_roundtrip():
    variant = ui.api_custom_candidate(dict(name='sample', structure='CC[C@H](O)C'))['variant']
    candidate = {key: variant[key] for key in ('id', 'pdb_text', 'sdf_text')}
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        site = json.loads((pc.ROOT / 'config/cluster.example.json').read_bytes())
        site.update(resource_bundle=td, python=sys.executable, modules=[], path_prepend=[])
        site['software'] = {key: sys.executable for key in site['software']}
        (root / 'isostat').write_text('test')
        for preset, methods in [('standard_nmr', ['NMR_fast', 'NMR_acc']),
                                ('full_evidence', ['NMR_fast', 'NMR_acc']),
                                ('custom', ['NMR_fast', 'NMR_acc', 'NMR_ctrl']),
                                ('conformers_only', [])]:
            folder = root / preset
            data = dict(candidates=[candidate], task_preset=preset, mode='export',
                        directory=str(folder), solvent='chloroform')
            if preset == 'custom':
                data.update(nmr_methods=methods, modules=dict(coupling=True, ecd=True,
                                                            ecd_solvent='chloroform'))
            ui.api_prepare(data)
            archive = ui.api_export_zip(data)['bytes']
            restored = ui.api_import_export(dict(zip_base64=base64.b64encode(archive).decode()))
            assert restored['has_structures']
            manifest = folder / 'studio_export.json'
            assert restored['manifest'] == json.loads(manifest.read_bytes())
            project = root / (preset + '_project')
            with patch.object(pc, 'load_site', return_value=site):
                pc.prepare_from_export(project, manifest)
            job = json.loads((project / 'job.json').read_bytes())
            assert job['methods'] == methods
            if preset == 'custom':
                assert job['modules']['coupling'] and job['modules']['ecd']
                assert job['modules']['ecd_solvent'] == 'chloroform'


if __name__ == '__main__':
    test_studio_roundtrip()
    print('Studio export and import passed')
