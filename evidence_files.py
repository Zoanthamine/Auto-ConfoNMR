"""Read regular evidence files under a trusted root and fingerprint JSON values."""
import hashlib
import json
import os
from pathlib import Path
import stat


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _checked(path, *, directory):
    metadata = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(metadata.st_mode)
            or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Invalid workflow dependency, links and special files are forbidden: {path}")
    return metadata


def _read_member(root, name):
    path = root / name
    try:
        # The caller selects the installation root. Check it and every
        # component below it before opening the named dependency.
        parent = root
        _checked(parent, directory=True)
        for part in Path(name).parts[:-1]:
            parent = parent / part
            _checked(parent, directory=True)
        meta = _checked(path, directory=False)
        with path.open("rb") as stream:
            if not os.path.samestat(meta, os.fstat(stream.fileno())):
                raise ValueError(f"Workflow dependency changed while opening: {name}")
            return stream.read()
    except OSError as exc:
        raise ValueError(f"Cannot read workflow dependency {name}: {exc}") from exc
