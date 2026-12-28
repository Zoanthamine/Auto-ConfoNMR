"""Trusted test harness for detached execution. No external chemistry programs."""
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent)]
import ledger_store
from test_freeze_local import LocalCase
from test_plan_budget import LIMITS


def fixed_tool(argv, *, cwd, stdout, **kwargs):
    # Each candidate's first tool must use its own frozen SDF.
    from rdkit import Chem
    folder = Path(cwd)
    candidate = sys.argv[-1]
    root = Path(sys.argv[2]).parent
    assert not any(key.startswith("PBS_") for key in os.environ)
    assert folder.is_relative_to(root / "过程文件" / candidate)
    if (root.parent / (candidate + ".fail")).exists():
        stdout.write(b"Simulated tool failure\n")
        return subprocess.CompletedProcess(argv, 7)
    frame = Chem.MolToXYZBlock(Chem.MolFromMolFile(str(root / f"inputs/{candidate}.sdf"),
                                                  removeHs=False)).splitlines()
    frame[1] = "-1.0000"
    name = Path(argv[0]).name
    if name == "obabel.exe":
        output = argv[argv.index("-O") + 1]
        if output == "molecule.mol2":
            assert Path(argv[1]) == root / f"inputs/{candidate}.sdf"
            if (root.parent / "hold").exists():
                (root.parent / (candidate + ".ready")).touch()
                deadline = time.monotonic() + 30
                while (root.parent / "hold").exists():
                    if time.monotonic() > deadline:
                        raise TimeoutError("Fixture synchronization failed")
                    time.sleep(.02)
    elif name == "crest.exe":
        stdout.write(b"CREST terminated normally\n")
        output = "crest_ensemble.xyz" if "-mdopt" in argv else "crest_conformers.xyz"
    else:
        assert name == "isostat", argv
        output = "cluster.xyz"
    (folder / output).write_text("\n".join(frame) + "\n")
    return subprocess.CompletedProcess(argv, 0)


if __name__ == "__main__":
    root = Path(sys.argv[2]).parent.parent if sys.argv[1:2] == ["run"] else Path.cwd().parent
    with patch.object(ledger_store, "_directory", return_value=root / "private"):
        if sys.argv[1:2] == ["run"]:
            import managed_v5
            with patch("sampling.openconf_candidates", return_value=([], {"enabled": False})), \
                    patch("subprocess.run", side_effect=fixed_tool), \
                    patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
                managed_v5._main()
        else:
            import managed_host
            import managed_v5
            with patch.object(managed_v5, "__file__", str(HERE)), \
                    patch("site_doctor.diagnose", side_effect=LocalCase.diagnose), \
                    patch("managed_resources.observe", return_value=dict(limits=LIMITS, free={"fixture": 1000})), \
                    patch("managed_resources.costs", return_value={"output": ("fixture", 1)}):
                managed_host._main()
