"""A host-provided disposable configuration. No working scheduler or scientific tool."""
from functools import cache
import json
from pathlib import Path

from pbs_project import Reservation, Upload
import studio_requests
from test_portable_project import portable_payload


@cache
def bundle(count=5, quick=True):
    payload = portable_payload()
    if quick:
        payload.update(task_preset="conformers_only", modules={"conformer_weight": "gfn2_energy"},
                       sampling_engine="crest_gfn2_quick", openconf_enabled=False,
                       experiment_rows=[], assignment_rows=[])
        pair = payload["candidates"]
        payload["candidates"] = [dict(pair[i % 2], id=chr(65 + i)) for i in range(count)]
    return studio_requests.api_export_zip(payload)["bytes"]


def private_site(root, preview=None):
    path = root / "private.json"
    if not path.exists():
        source = Path(__file__).resolve().parents[2]
        site = json.loads((source / "config/cluster.example.json").read_bytes())
        site.update(projects_root=str(root), resource_bundle=str(root), scratch_root=str(root / "scratch"),
                    python=str(root / "unused" / "python"), modules=[], path_prepend=[],
                    software={key: str(root / "unused" / key) for key in site["software"]})
        site["scheduler"]["walltime"] = "01:00:00"
        (root / "isostat").write_bytes(b"synthetic")
        (root / "isostat").chmod(0o755)
        path.write_text(json.dumps(site), encoding="utf8")
    p = preview or dict(cores=4, memory_gb=12, maxcore=2048,
                        argv=["-q", "pub_cpu", "-l", "nodes=1:ppn=4", "-l", "walltime=01:00:00"])
    return Reservation(path, "lab.invalid", "pbs-user", p["cores"], p["memory_gb"],
                       p["maxcore"], tuple(p["argv"]))


def upload(root, count=5, preview=None):
    return Upload(private_site(root, preview), bundle(count))
