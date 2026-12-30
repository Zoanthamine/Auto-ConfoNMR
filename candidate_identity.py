"""Strict V5 input identity and JSON comparisons for local recovery."""
import json
from pathlib import Path
import re
import stat

import module_options
from evidence_files import _checked, _read_member, fingerprint
from sampling_chemistry import sdf_reference
from science_config import calculation_config, resolve_calculation_paths
from science_runtime import digest, require


def _fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate JSON field")
    return result


def load_json(raw):
    data = json.loads(raw, object_pairs_hook=_fields)
    fingerprint(data)  # reject non-finite numbers, including overflow
    return data


def read_json(path):
    return load_json(path.read_bytes())


def check_json(actual, expected, name):
    # JSON type equality matters for counts, coordinates and weights.
    require(fingerprint(actual) == fingerprint(expected), "Inconsistent " + str(name))


def regular_files(folder):
    """Reject links and special files before any V5 parser opens a file."""
    _checked(folder, directory=True)
    for path in folder.iterdir():
        if stat.S_ISDIR(path.lstat().st_mode):
            yield from regular_files(path)
        else:
            require(_checked(path, directory=False).st_nlink == 1, "Linked evidence file")
            yield path


def candidate_context(root, candidate):
    cfg = load_json(_read_member(root, "job.json"))
    require(cfg["output"] in ("过程文件", "work"), "Unexpected output")
    for item in cfg["candidates"]:
        cid = item["id"]
        require(re.fullmatch(r"[A-Za-z0-9_-]+", cid) and
                item["input"] in (f"inputs/{cid}.sdf", f"inputs/{cid}.pdb", f"inputs/{cid}.xyz"),
                "Unexpected candidate input")
    module_options.validate(cfg)
    inputs = set(regular_files(root / "inputs"))
    require(all(root / c["input"] in inputs for c in cfg["candidates"]), "Missing input")
    _checked(root / "workflow", directory=True)
    resources = root / "workflow/resources"
    files = {p.name: digest(p) for p in regular_files(resources) if p.parent == resources}
    # Check the directory before resolve_calculation_paths can follow a link.
    output = root / cfg["output"]
    _checked(output, directory=True)
    cfg = resolve_calculation_paths(cfg, root)
    target, = (item for item in cfg["candidates"] if item["id"] == candidate)
    source = Path(target["input"])
    identity = dict(config=calculation_config(cfg), candidate=target, input_sha256=digest(source),
                    resources_sha256=files)
    sdf = sdf_reference(source)
    if sdf is not None and sdf != source:
        identity["sdf_sha256"] = digest(sdf)
    return cfg, source, resources, identity


INVALID_DATA = (OSError, LookupError, TypeError, AttributeError, ArithmeticError, RuntimeError)
