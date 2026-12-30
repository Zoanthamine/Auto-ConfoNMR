"""Private directory policy against in-memory descriptors only. No account or file access."""
import ctypes as c
from ctypes import wintypes as w
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import local_windows_native as native


# Local Service has a public well-known SID with a short SDDL spelling.
SERVICE = "S-1-5-19"
ALLOW = "(A;OICI;FA;;;LS)"
SYSTEM = "(A;OICI;FA;;;SY)"
POLICY = "O:LSD:P" + ALLOW + SYSTEM


class AliasFixture:
    """On non-Windows hosts only, model one known alias for the comparison tests."""
    def __init__(self):
        self.buffers = []

    def write(self, out, text):
        buf = c.create_unicode_buffer(text)
        self.buffers.append(buf)
        c.cast(out, c.POINTER(c.c_void_p))[0] = c.addressof(buf)
        return True

    def encode(self, text, revision, out, size):
        return self.write(out, text)

    def decode(self, descriptor, revision, fields, out, size):
        return self.write(out, c.wstring_at(descriptor).replace(SERVICE, "LS"))

    def free(self, pointer):
        pass


class PrivateAclTests(unittest.TestCase):
    def setUp(self):
        # Never resolve the process token or call the real filesystem APIs.
        self.enterContext(patch.object(native, "_sid", return_value=SERVICE))
        self.same_principals = True
        if os.name == "nt":
            api = c.windll.advapi32
            self.encode = api.ConvertStringSecurityDescriptorToSecurityDescriptorW
            self.decode = api.ConvertSecurityDescriptorToStringSecurityDescriptorW
            self.free = c.windll.kernel32.LocalFree
            self.enterContext(patch.object(api, "GetNamedSecurityInfoW", self.read))
            self.enterContext(patch.object(c.windll.kernel32, "CreateDirectoryW", self.create))
        else:
            codec = AliasFixture()
            self.encode, self.decode, self.free = codec.encode, codec.decode, codec.free
            adv = SimpleNamespace(ConvertStringSecurityDescriptorToSecurityDescriptorW=self.encode,
                                  ConvertSecurityDescriptorToStringSecurityDescriptorW=self.decode,
                                  GetNamedSecurityInfoW=self.read)
            kernel = SimpleNamespace(CreateDirectoryW=self.create, LocalFree=self.free)
            self.enterContext(patch.object(c, "windll", SimpleNamespace(advapi32=adv, kernel32=kernel),
                                           create=True))
            self.enterContext(patch.object(native, "_same_principals",
                                           side_effect=lambda a, b: self.same_principals))
        self.calls = []
        self.actual = POLICY

    def create(self, path, attributes):
        self.calls.append("create")
        descriptor = c.c_void_p(attributes._obj.descriptor)
        text = w.LPWSTR()
        self.assertTrue(self.decode(descriptor, 1, 5, c.byref(text), None))
        try:
            self.assertTrue(text.value == POLICY and SERVICE not in text.value)
        finally:
            self.free(text)
        return True

    def read(self, path, kind, fields, owner, group, dacl, sacl, out):
        self.calls.append("read")
        self.assertEqual((kind, fields), (1, 5))
        if self.actual is None:
            return 5  # ERROR_ACCESS_DENIED
        self.assertTrue(self.encode(self.actual, 1, out, None))
        return 0

    def test_equivalent_alias_on_creation_and_reopen(self):
        native._private_acl("fixture", True)
        native._private_acl("fixture", False)
        self.assertEqual(self.calls, ["create", "read", "read"])

    def test_strict_owner_and_dacl_on_creation_and_reopen(self):
        changes = {
            "owner": "O:NSD:P" + ALLOW + SYSTEM,
            "unprotected": "O:LSD:" + ALLOW + SYSTEM,
            "auto-inherited": "O:LSD:PAI" + ALLOW + SYSTEM,
            "absent": "O:LS",
            "null": "O:LSD:PNO_ACCESS_CONTROL",
            "empty": "O:LSD:P",
            "other trustee": POLICY.replace(";;;LS)", ";;;NS)"),
            "missing system": "O:LSD:P" + ALLOW,
            "extra allow": POLICY + "(A;OICI;FA;;;BA)",
            "duplicate": POLICY + ALLOW,
            "reordered": "O:LSD:P" + SYSTEM + ALLOW,
            "mask": POLICY.replace(";FA;", ";FR;", 1),
            "deny": POLICY.replace("(A;", "(D;", 1),
            "missing inheritance": POLICY.replace(";OICI;", ";CI;", 1),
            "inherited": POLICY.replace(";OICI;", ";OICIID;", 1),
            "inherit only": POLICY.replace(";OICI;", ";OICIIO;", 1),
        }
        for name, value in changes.items():
            self.actual = value
            for create in (False, True):
                with self.subTest(change=name, create=create):
                    self.calls.clear()
                    with self.assertRaisesRegex(native.Blocked, "^unsafe_acl$"):
                        native._private_acl("fixture", create)
                    self.assertEqual(self.calls, ["create", "read"] if create else ["read"])

    def test_text_match_never_overrides_different_binary_principals(self):
        # Force the two serializations equal. Windows still compares the true
        # owner SID and both binary ACEs, even with a colliding text alias.
        self.same_principals = False
        with patch.object(native, "_sddl", return_value=POLICY):
            for name, value in (
                ("owner", "O:NSD:P" + ALLOW + SYSTEM),
                ("trustee", POLICY.replace(";;;LS)", ";;;NS)")),
                ("mask", POLICY.replace(";FA;", ";FR;", 1)),
                ("order", "O:LSD:P" + SYSTEM + ALLOW),
                ("inherited", POLICY.replace(";OICI;", ";OICIID;", 1)),
                ("extra", POLICY + ALLOW),
                ("null", "O:LSD:PNO_ACCESS_CONTROL"),
            ):
                self.actual = value
                with self.subTest(change=name), self.assertRaisesRegex(native.Blocked, "^unsafe_acl$"):
                    native._private_acl("fixture", False)

    def test_read_failure_cannot_confirm_permissions(self):
        self.actual = None
        for create in (False, True):
            with self.subTest(create=create), self.assertRaisesRegex(native.Blocked, "^acl_unknown$"):
                native._private_acl("fixture", create)
