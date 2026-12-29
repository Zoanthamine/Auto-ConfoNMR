"""T43. Send a pinned ensemble through both ends of P10, without launching WSL."""
import json
from pathlib import PurePosixPath
from subprocess import CompletedProcess
from unittest.mock import patch

import portable_archive
import wsl_channel as client
import wsl_entry as entry
import wsl_protocol as wire
from ensemble_cases import bundle
from site_probes import fingerprint
from test_freeze_local import LocalCase
from test_plan_budget import LIMITS, REQUEST
from test_wsl_entry import COST, TARGET


class EnsembleChannelTests(LocalCase):
    def setUp(self):
        super().setUp()
        raw, self.ensemble = bundle()
        self.files = portable_archive.read_zip(raw)
        folder = self.root / "export"
        (folder / "inputs").mkdir(parents=True)
        for name, text in self.files.items():
            (folder / name).write_bytes(text.encode())
        self.manifest = folder / portable_archive.MANIFEST
        self.options = dict(limits=LIMITS, request=REQUEST, ensemble=self.ensemble)
        self.channel = client.Channel(TARGET, self.root, COST)
        self.enterContext(patch.object(self.channel, "_connect", return_value=([], "/work", {})))
        self.enterContext(patch.object(client, "_mount", return_value="unavailable"))
        self.enterContext(patch.object(client, "_run", side_effect=self.receive))
        self.identity = self.enterContext(patch.object(entry, "_identity"))
        self.enterContext(patch("personal_site.load_site", return_value=self.site))
        self.enterContext(patch.object(entry, "_capacity", return_value=LIMITS))
        self.enterContext(patch.object(entry, "_storage", return_value=dict(
            roles=dict(work="dev", scratch="dev"),
            volumes=dict(dev=dict(required_bytes=500, free_bytes=501)))))
        self.requests = []
        self.damage = lambda result: None

    def receive(self, args, *, data, timeout):
        message = wire.decode(data)
        self.requests.append(message)
        reply = wire.decode(entry.respond(data))
        if "result" in reply:
            result = reply["result"]
            receipt = result.get("receipt")
            if receipt is not None:
                # The receiver's temporary directory may be on Windows.
                receipt["root"] = str(PurePosixPath("/work") / message["body"]["project"])
            self.damage(result)
            for name, key in (("plan", "plan_id"), ("receipt", "freeze_id")):
                if name in result:
                    record = result[name]
                    del record[key]
                    record[key] = fingerprint(record)
        return CompletedProcess(args, 0, wire.encode(reply), b"")

    def test_derived_files_are_verified_at_both_ends(self):
        preview = self.channel.preview(self.manifest, **self.options)
        data = self.requests[-1]["body"]["data"]
        self.assertEqual(data["files"], self.files)
        self.assertEqual(data["ensemble"], self.ensemble)
        plan = preview["plan"]
        self.assertEqual(plan["source"]["kind"], "verified_ensemble")
        self.assertEqual(plan["input_sha256"], preview["sha256"])
        result = self.channel.create(self.manifest, project="derived", plan_id=plan["plan_id"],
                                     accept_changes=True, **self.options)
        self.assertEqual(result["sha256"], preview["sha256"])
        originals = {"inputs/ensemble.json": self.ensemble["text"]}
        for row in json.loads(self.ensemble["text"])["candidates"]:
            originals[f'inputs/{row["id"]}.xyz'] = row["xyz"]
        for name, text in originals.items():
            self.assertEqual(result["receipt"]["files"][name], preview["sha256"][name])
            self.assertEqual((self.root / "derived" / name).read_bytes(), text.encode())

    def test_broken_pin_or_extra_fields_do_not_reach_site(self):
        for extra in (dict(text=self.ensemble["text"] + " "), dict(path="override")):
            with self.assertRaises(wire.ChannelError):
                self.channel.preview(self.manifest, **dict(self.options, ensemble=dict(self.ensemble, **extra)))
        self.assertEqual(self.requests, [])
        data = wire.packet(self.files, ensemble=self.ensemble)
        for key in ("ensemble", "sha256"):
            with self.assertRaises(wire.ChannelError):
                wire.unpack(dict(data, **{key: None}))
        data["sha256"].pop("inputs/A.xyz")
        with self.assertRaises(wire.ChannelError):
            wire.unpack(data)
        self.identity.assert_not_called()

    def test_no_downgrade_or_resealed_sampling_reply(self):
        preview = self.channel.preview(self.manifest, **self.options)
        with self.assertRaisesRegex(wire.ChannelError, "plan_rejected"):
            self.channel.create(self.manifest, project="derived", plan_id=preview["plan"]["plan_id"],
                                limits=LIMITS, request=REQUEST, accept_changes=True)
        self.assertFalse((self.root / "derived").exists())
        self.damage = lambda result: result["plan"]["source"].update(kind="new_sampling")
        with self.assertRaisesRegex(wire.ChannelError, "invalid_response"):
            self.channel.preview(self.manifest, **self.options)

    def test_incomplete_receipt_is_unknown_after_create(self):
        plan = self.channel.preview(self.manifest, **self.options)["plan"]
        self.damage = lambda result: result["receipt"]["files"].pop("inputs/B.xyz")
        with self.assertRaisesRegex(wire.ChannelError, "creation_unknown"):
            self.channel.create(self.manifest, project="derived", plan_id=plan["plan_id"],
                                accept_changes=True, **self.options)
        self.assertTrue((self.root / "derived").exists())
        self.assertEqual([m["action"] for m in self.requests], ["preview", "create"])
