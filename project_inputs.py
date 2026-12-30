"""Portable Studio input names and bounds. No archives or file handles."""
from pathlib import PureWindowsPath
import re
import unicodedata


MANIFEST = "studio_export.json"
TABLES = ("experiment.csv", "assignments.csv")
MAX_ZIP_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024


def is_studio_data(name):
    return name in (MANIFEST, *TABLES) or re.fullmatch(r"inputs/[A-Za-z0-9_-]+\.(pdb|sdf)", name)


def _fold(name):
    return unicodedata.normalize("NFKC", name).casefold()


def _check_name(name, is_dir, seen):
    """Check portable names before any OS-specific path conversion."""
    parts = name.split("/")
    if len(parts) > 32:  # Studio writes at most three levels. Bound the implicit directory index.
        raise ValueError("便携包路径层级过深")
    key = ()
    for index, part in enumerate(parts):
        folded = _fold(part)
        if (not folded or len(part.encode("utf-8")) > 255 or folded.endswith((".", " "))
                or re.search(r'[\\/:*?"<>|\x00-\x1f]', folded)
                or PureWindowsPath(folded).is_reserved()):
            raise ValueError("便携包包含非法路径：" + name)
        key += (folded,)
        # Implicit directories also matter: inputs/A.pdb and INPUTS/B.pdb
        # would merge two different directories on a case-insensitive volume.
        last = index == len(parts) - 1
        directory = not last or is_dir
        if key in seen:
            spelling, was_dir, explicit = seen[key]
            if spelling != part or not directory or not was_dir or (last and explicit):
                raise ValueError("便携包路径重复或冲突：" + name)
            if not last:
                continue
        seen[key] = (part, directory, last)


def validate_relative_path(name):
    """Apply the same portable path rules to declarations and generated filenames."""
    _check_name(name, False, {})


def candidate_id(stem):
    return re.sub(r'[^A-Za-z0-9_-]', '_', stem)
