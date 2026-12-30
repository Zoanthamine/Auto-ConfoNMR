"""Explain private-directory refusals on Windows CI using booleans only.

Inspect a newly created, empty test directory. Never modify an ACL or
relabel a refused directory. The normal local suites retain the verdict.
"""
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import sys
import tempfile

P = c.c_void_p
OWNER_DACL = 0x5


def require(value):
    if not value:
        raise RuntimeError()


def serialize(api, kernel, descriptor):
    text = w.LPWSTR()
    require(api.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        descriptor, 1, OWNER_DACL, c.byref(text), None))
    try:
        return text.value
    finally:
        kernel.LocalFree(text)


class Acl(c.Structure):
    _fields_ = [("revision", w.BYTE), ("pad", w.BYTE), ("size", w.WORD),
                ("count", w.WORD), ("tail", w.WORD)]


def parts(api, descriptor):
    owner, acl = P(), P()
    default, present = w.BOOL(), w.BOOL()
    control, revision = w.WORD(), w.DWORD()
    require(api.GetSecurityDescriptorControl(descriptor, c.byref(control), c.byref(revision)))
    require(api.GetSecurityDescriptorOwner(descriptor, c.byref(owner), c.byref(default)))
    require(owner.value and api.IsValidSid(owner))
    require(api.GetSecurityDescriptorDacl(
        descriptor, c.byref(present), c.byref(acl), c.byref(default)))
    rows = []
    if present and acl.value:
        require(api.IsValidAcl(acl))
        header = c.cast(acl, c.POINTER(Acl)).contents
        for index in range(header.count):
            address = P()
            require(api.GetAce(acl, index, c.byref(address)))
            length = int.from_bytes(c.string_at(address, 4)[2:], "little")
            require(4 <= length <= header.size)
            rows.append(c.string_at(address, length))
    return owner, control.value, bool(present and acl.value), rows


def compare(api, kernel, expected, actual, literal):
    wanted = serialize(api, kernel, expected)
    read_back = serialize(api, kernel, actual)
    lhs, control, _, items = parts(api, expected)
    rhs, seen, present, rows = parts(api, actual)
    require(len(items) == 2)
    return {
        "expected_text_round_trips": wanted == literal,
        "literal_text_matches": read_back == literal,
        "canonical_text_matches": read_back == wanted,
        "owner_matches": bool(api.EqualSid(lhs, rhs)),
        "dacl_present_non_null": present,
        "dacl_protected": bool(seen & 0x1000),
        "dacl_auto_inherited": bool(seen & 0x0400),
        "dacl_control_matches": (control & 0x150C) == (seen & 0x150C),
        "ace_count_matches": len(rows) == len(items),
        "ace_bytes_and_order_match": rows == items,
        "ace_bytes_match_unordered": sorted(rows) == sorted(items),
        "all_aces_explicit": bool(rows) and all(not r[1] & 0x10 for r in rows),
        "all_aces_allow": bool(rows) and all(r[0] == 0 for r in rows),
        "ace_flags_match": [r[1] for r in rows] == [r[1] for r in items],
        "masks_match": [r[4:8] for r in rows] == [r[4:8] for r in items],
        "trustees_match_in_order": [r[8:] for r in rows] == [r[8:] for r in items],
    }


def inspect(native, path):
    api, kernel = c.windll.advapi32, c.windll.kernel32
    sid = native._sid()
    literal = f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)"
    expected, actual = P(), P()
    require(api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        literal, 1, c.byref(expected), None))
    try:
        require(api.GetNamedSecurityInfoW(str(path), 1, OWNER_DACL,
                                          None, None, None, None, c.byref(actual)) == 0)
        try:
            return compare(api, kernel, expected, actual, literal)
        finally:
            kernel.LocalFree(actual)
    finally:
        kernel.LocalFree(expected)


def probe():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import local_windows_native as native

    result = {}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).resolve(strict=True) / "test-state"
        for name, create in (("create", True), ("reopen", False)):
            try:
                native.private_directory(path, create=create)
            except native.Blocked as exc:
                result[name + "_accepted"] = False
                result[name + "_unsafe_acl"] = str(exc) == "unsafe_acl"
            else:
                result[name + "_accepted"] = True
                result[name + "_unsafe_acl"] = False
        if path.is_dir():
            result.update(inspect(native, path))
    return result


if __name__ == "__main__":
    try:
        data = probe()
        require(all(type(v) is bool for v in data.values()))
        data["diagnostic_complete"] = "owner_matches" in data
    except Exception:
        data = {"diagnostic_complete": False}
    print(json.dumps(data, sort_keys=True))
