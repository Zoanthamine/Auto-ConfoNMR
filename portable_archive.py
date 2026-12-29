"""Read a bounded snapshot of Studio data. Never extract archive members."""

import io
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import unicodedata
import zipfile
import zlib

from stereo_enum import MAX_STRUCTURE_BYTES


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


def _read_text(stream, name, size, *, preserve_bom=False):
    if name.startswith("inputs/") and size > MAX_STRUCTURE_BYTES:
        raise ValueError("Studio 导出结构文件过大：" + name)
    raw = stream.read(size + 1)
    if len(raw) != size:
        raise ValueError("便携包文件大小不符：" + name)
    try:
        return raw.decode("utf-8" if preserve_bom else "utf-8-sig")
    except UnicodeError as exc:
        raise ValueError("便携包文件不是 UTF-8 文本：" + name) from exc


def read_zip(raw, *, strict_transfer=False):
    """Read only v1 data. Preserve UTF-8 BOMs when matching an independent byte digest."""
    if len(raw) > MAX_ZIP_BYTES:
        raise ValueError("ZIP 文件过大")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            seen, manifests = {}, []
            total = 0
            for info in zf.infolist():
                if info.orig_filename != info.filename:
                    raise ValueError("ZIP 包含非法路径")
                name = info.filename.removesuffix("/")
                _check_name(name, info.is_dir(), seen)
                expected = stat.S_IFDIR if info.is_dir() else stat.S_IFREG
                if (stat.S_IFMT(info.external_attr >> 16) not in (0, expected)
                        or info.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError("ZIP 包含链接或特殊文件：" + name)
                total += info.file_size
                if total > MAX_TOTAL_BYTES:
                    raise ValueError("ZIP 解压内容超出安全上限")
                if not info.is_dir() and name.split("/")[-1] == MANIFEST:
                    manifests.append(name)
            if len(manifests) != 1 or manifests[0].count("/") > 1:
                raise ValueError("ZIP 包需要唯一的 studio_export.json，位于根目录或一级子目录")
            prefix = manifests[0].removesuffix(MANIFEST)
            files = {}
            for info in zf.infolist():
                if not info.filename.startswith(prefix):
                    if is_studio_data(info.filename):
                        raise ValueError("ZIP 数据文件位于清单目录之外：" + info.filename)
                    continue
                name = info.filename[len(prefix):]
                if is_studio_data(name):
                    with zf.open(info) as stream:
                        files[name] = _read_text(stream, name, info.file_size, preserve_bom=strict_transfer)
            return files
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, zlib.error) as exc:
        raise ValueError("无法读取 ZIP 包：" + str(exc)) from exc


def _regular(path, *, directory=False):
    meta = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(meta.st_mode)
            or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("便携包路径类型无效，不能使用链接或特殊文件：" + path.name)
    return meta


def read_directory(manifest_path, *, strict_transfer=False):
    """Read adjacent v1 data. For transfer, preserve BOMs and reject shared files."""
    manifest = Path(manifest_path).expanduser()
    root = manifest.parent
    seen, files = {}, {}
    total = 0
    try:
        _regular(root, directory=True)
        paths = [(MANIFEST, manifest)]
        for item in root.iterdir():
            if _fold(item.name) not in (*TABLES, "inputs", _fold(manifest.name)):
                continue
            _check_name(item.name, item.name == "inputs", seen)
            if item.name in TABLES:
                paths.append((item.name, item))
            if item.name == "inputs":
                _regular(item, directory=True)
                for member in item.iterdir():
                    name = "inputs/" + member.name
                    _check_name(name, False, seen)
                    if is_studio_data(name):
                        paths.append((name, member))
        for name, path in paths:
            meta = _regular(path)
            if strict_transfer and meta.st_nlink != 1:
                raise ValueError("不能传输硬链接文件：" + name)
            total += meta.st_size
            if total > MAX_TOTAL_BYTES:
                raise ValueError("便携包内容超出安全上限")
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if not os.path.samestat(meta, opened) or (strict_transfer and opened.st_nlink != 1):
                    raise ValueError("读取期间便携包文件已变更：" + name)
                files[name] = _read_text(stream, name, meta.st_size, preserve_bom=strict_transfer)
        return files
    except OSError as exc:
        raise ValueError("无法读取 Studio 导出目录：" + str(exc)) from exc
