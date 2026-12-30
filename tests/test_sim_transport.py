"""Opt-in endpoint tests. Offline CI can discover test_sim_protocol.py separately."""
from importlib.util import find_spec
import json
import os
import sys
import unittest
from unittest.mock import patch

from simlab.transport import interrupted, replay


@unittest.skipUnless(sys.platform == "linux" and find_spec("asyncssh"),
                     "S02 untested: disposable Ubuntu and pinned transport wheels required")
class Transport(unittest.TestCase):
    def test_live_transfer_interruption_reclaims_everything(self):
        result = interrupted()
        self.assertEqual(result, dict(bytes=9, removed=True, sessions=0,
                                      isolation=dict(loopback=2, external_connections=0,
                                                     real_pbs=0, real_orca=0, processes=0)))

    def test_rebuild_has_the_same_events_without_identity_secrets(self):
        with patch.dict(os.environ, {"HOME": "/nonexistent", "SSH_AUTH_SOCK": "/invalid",
                                     "HTTPS_PROXY": "unavailable", "SSH_ASKPASS": "never"}):
            result = replay()
        self.assertEqual(result, replay())
        evidence = json.dumps(result)
        for forbidden in ("PRIVATE", "simulation-", "/tmp/", "127.0.0.1", "ssh-ed25519 "):
            self.assertNotIn(forbidden, evidence)
        self.assertEqual(result["handshake"]["key"], "ssh-ed25519")
        self.assertEqual(result["handshake"]["sftp"], 3)
        self.assertEqual(result["versions"]["asyncssh"], "2.25.0")
        self.assertEqual(result["isolation"], dict(loopback=10, external_connections=0,
                                                   real_pbs=0, real_orca=0, processes=0))
        self.assertEqual(result["cleanup"], dict(
            before=["escape", "known_hosts.initial", "known_hosts.reverified", "sentinel",
                    "shared", "snapshot", "work"], removed=True, sessions=0))
        self.assertEqual(result["SIM-02"], dict(wrong_subject_writes=0, uploads=0, events=[
            "pinned", "host-changed:verify-again", "account-denied", "key-denied", "revoked",
            "second-factor-denied", "simulated-challenge-ok", "jump-unavailable", "same-subject"]))
        self.assertEqual(result["SIM-06"], dict(
            interrupted_at=9, bytes=27, quota=18, writes=[[0, 9], [9, 9], [9, 9]],
            bad_activations=0, accepted=0,
            digest="df5ff142fed2a9fe7a85edf7b9bf2671c2bf28bdd0b84c067253d2be6c195c6a",
            events=["read-only-denied", "link-denied", "traversal-denied", "quota-denied",
                    "unknown-data-denied", "partial-denied", "disconnected", "prefix-verified",
                    "same-size-digest-denied", "original-frozen"]))
