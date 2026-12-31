"""Offline checks only. No ambient registration, home directory or scheduler."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pbs_environment import required
from pbs_inspection import Inspection
from pbs_panel import inspection_panel
from pbs_ssh import Profile, ReadChannel

PIN = 'b' * 64


def result(mode="quick"):
    return dict(schema=1, identity=True, client=True, python="3.12.1",
                arch="x86_64", mode=mode, queue="route", route="matched",
                scheduler="torque", version="4.2.7", storage="private", scratch="visible",
                publication="reserved", available_gib=13,
                tools={k:"visible" for k in required(mode)},
                optional={} if mode=="quick" else {"scipy":"missing"})


def demo_profile():
    return Profile("desk.invalid", 22, "operator", Path.cwd()/"synthetic_key",
                   Path.cwd()/"synthetic_known", PIN, "env/bin/python", "checkout", "testnode")


class FakeRead:
    def __init__(self):
        self.calls = []
        self.replies = []
        self.time = 1
        self.profile = demo_profile()

    def __call__(self, mode):
        self.calls.append(mode)
        if self.replies:
            return self.replies.pop(0)
        if mode == "identity":
            return {k:v for k,v in result().items() if k in ("schema","identity","client")}
        return result(mode)

    def wizard(self):
        return Inspection(self.profile.registration(), lambda: self.time,
                          lambda: ReadChannel(self, self.profile.registration(), self.time + 120))


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.read = FakeRead()
        self.model = self.read.wizard()

    def test_explicit_identity_check_and_task_aware_inspection(self):
        self.assertEqual(self.read.calls, [])
        view = self.model.act("connect",0)
        self.assertEqual(self.read.calls, ["identity"])
        self.assertEqual(view["step"],"connected")
        view = self.model.act("quick",1)
        self.assertEqual(view["step"],"checked")
        self.assertEqual(view["facts"]["node"],"pending")
        self.assertNotIn("orca",view["facts"]["tools"])
        view = self.model.act("refine",2)
        self.assertEqual(view["facts"]["tools"]["orca"], "visible")
        self.assertEqual(view["facts"]["optional"],{"scipy":"missing"})
        self.assertIn("SciPy",inspection_panel(view))
        self.assertEqual(self.read.calls,["identity","quick","refine"])
        for text in [json.dumps(view),inspection_panel(view),inspection_panel(view,english=True)]:
            for secret in ("desk.invalid", "operator", PIN, "checkout", "testnode", "synthetic_key"):
                self.assertNotIn(secret,text)
            self.assertNotIn('data-action="submit"',text)
        self.assertEqual(self.model.act("logout",3)["step"],"offline")
        self.assertNotIn("facts",self.model.view())
        self.assertRaises(PermissionError,self.model.act,"quick",4)
        self.assertEqual(len(self.read.calls),3)

    def test_no_write_port_and_stale_buttons(self):
        self.model.act("connect",0)
        for action in ("create","prepare","status","submit","cancel","publish","transfer",
                       "freeze","upload","refresh","check",None,True,["refine"]):
            with self.subTest(action=action), self.assertRaises(PermissionError):
                self.model.act(action,1)
        for revision in (True,0,-1,"1"):
            with self.assertRaises(ValueError):
                self.model.act("quick",revision)
        self.assertEqual(self.read.calls,["identity"])

    def test_renewal_identity_and_expiry(self):
        self.model.act("connect",0)
        self.read.replies.append(dict(result(),identity=False))
        with self.assertRaises(PermissionError):
            self.model.act("quick",1)
        self.assertEqual(self.model.view()["step"],"offline")
        self.model.act("connect",2)
        self.read.time += 120
        self.assertEqual(self.model.view()["step"],"expired")
        self.assertNotIn("facts",self.model.view())
        self.assertEqual(self.read.calls,["identity","quick","identity"])

    def test_reject_extra_output_bad_types_and_incomplete_inventories(self):
        for key,value in (("schema",True),("host","private"),("mode","refine"),("python","3.12 user"),
                          ("tools",{}),("available_gib",True),("queue","<script>"),("arch","injected"),
                          ("tools",dict(result()["tools"], python="user@host"))):
            model = self.read.wizard()
            model.act("connect",0)
            self.read.replies.append(dict(result(),**{key:value}))
            with self.subTest(key=key), self.assertRaises(PermissionError):
                model.act("quick",1)
            self.assertNotIn("facts",model.view())

    def test_mfa_cannot_be_claimed_and_client_is_required(self):
        for bad in [dict(schema=1,identity=True,client=False),
                    dict(schema=1,identity=True,client=True,grants=["submit"])]:
            self.read.replies.append(bad)
            with self.assertRaises(PermissionError):
                self.read.wizard().act("connect",0)
        reg = replace(self.read.profile.registration(), require_mfa=True)
        with self.assertRaises(PermissionError):
            Inspection(reg,lambda:1,lambda:ReadChannel(self.read,reg,60)).act("connect",0)

    def test_disconnect_on_changed_binding_and_guard_failure(self):
        model = self.read.wizard()
        model.act("connect",0)
        model.act("refine",1)
        with self.assertRaises(PermissionError):
            model.act("quick",2,guard=lambda: (_ for _ in ()).throw(PermissionError("untrusted UI")))
        self.assertNotIn("facts",model.view())
        self.assertEqual(self.read.calls,["identity","refine"])


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.record = ("Queue: pub_cpu\n    queue_type = Route\n"
                       "    route_destinations = qa,qb\n    enabled = True\n    started = True\n")

    def test_queue_identity_and_mixed_errors(self):
        from pbs_probe import _queue_state
        def check(out,err="",rc=0,approved=None):
            return _queue_state(subprocess.CompletedProcess([],rc,out,err),
                                ["qa","qb"] if approved is None else approved)
        self.assertEqual(check(self.record), ("route","matched"))
        self.assertEqual(check(self.record,approved=["qa"]), ("route","mismatch"))
        self.assertEqual(check(self.record.replace("True","False")), ("disabled","unknown"))
        for out,err,rc in [(self.record,"cannot connect",0),(self.record,"",1),
                           (self.record*2,"",0),(self.record+"   enabled = True\n","",0),
                           (self.record.replace("pub_cpu","other"),"",0),
                           (self.record+"\nqstat: timed out","",0)]:
            self.assertEqual(check(out,err,rc), ("unknown","unknown"))

    def test_service_selection(self):
        import pbs_probe
        import os
        site = {"scheduler": {"type": "pbs", "node_resource": "nodes=1:ppn={cores}",
                              "queue": "pub_cpu", "torque_execution_queues": ["qb", "qa"]}}
        reply = subprocess.CompletedProcess([], 0, self.record, "")
        for login, server in ((None, ""), ("login-a", ""), ("login-a", "explicit")):
            with self.subTest(login=login, server=server), patch.dict(os.environ):
                os.environ.pop("PBS_SERVER", None)
                if login:
                    os.environ["PBS_SERVER"] = login
                with patch.object(subprocess, "run", return_value=reply) as run:
                    pbs_probe._scheduler("qstat", site, server)
                    self.assertEqual([c.kwargs["env"].get("PBS_SERVER") for c in run.call_args_list],
                                     [server or None] * 2)
                self.assertEqual(os.environ.get("PBS_SERVER"), login)
        profile = demo_profile()
        self.assertNotEqual(profile.site_tag(), replace(profile, server="second").site_tag())

    def test_fixed_query_only(self):
        import pbs_probe
        site={"scheduler":{"type":"pbs","node_resource":"nodes=1:ppn={cores}",
                           "queue":"pub_cpu","torque_execution_queues":["qb","qa"]}}
        version = subprocess.CompletedProcess([],0,"","Version: 4.2.7\nCommit: "+"a"*40+"\n")
        listing = subprocess.CompletedProcess([],0,self.record,"")
        with patch.object(subprocess,"run",side_effect=[version,listing]) as run:
            self.assertEqual(pbs_probe._scheduler("qstat",site,"fixture"),("torque","4.2.7","route","matched"))
            self.assertEqual([c.args[0] for c in run.call_args_list],
                             [["qstat","--version"],["qstat","-f","-Q","-1","pub_cpu"]])
        site["scheduler"]["queue"]="other"
        with patch.object(subprocess,"run",return_value=version) as run:
            self.assertEqual(pbs_probe._scheduler("qstat",site,"fixture")[2],"unsupported")
            self.assertEqual(run.call_count,1)

    def test_registration_and_transport_boundaries(self):
        import pbs_ssh
        profile = demo_profile()
        for change in (dict(host="-options"),dict(host="bad;command"),dict(port=True),dict(pin="invalid"),
                       dict(installation="../other"),dict(python="/bin/a"),dict(python="bin/python;id"),
                       dict(python="py env"),dict(server="host,other=1")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(profile,**change)
        with self.assertRaises(ValueError):
            Profile.load('{"user":"a","user":"b"}')
        argv = pbs_ssh._argv(profile,Path.cwd()/"pinned")
        self.assertIn("StrictHostKeyChecking=yes",argv)
        self.assertIn("IdentityAgent=none",argv)
        self.assertIn("ClearAllForwardings=yes",argv)
        self.assertIn("ForwardAgent=no",argv)
        self.assertIn("BatchMode=yes",argv)
        self.assertNotIn("qsub",str(argv))
        for mode in ("quick","refine","identity","fixed","ecd"):
            data = pbs_ssh._payload(profile,mode)
            self.assertFalse(any(x in data for x in (b"qsub",b"qdel",b"scp ",b"shell=True",b"desk.invalid")))
            compile(data,"<probe>","exec")
        with patch.object(subprocess,"run") as command, self.assertRaises(PermissionError):
            pbs_ssh.inspect_site(profile,"submit")
        command.assert_not_called()

    def test_only_registered_key_and_well_formed_replies(self):
        import pbs_ssh
        from hashlib import sha256
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder).resolve()
            identity,hosts=p/"key",p/"hosts"
            for f in (identity,hosts):
                f.write_bytes(b"fixture")
            profile=replace(demo_profile(),identity=identity,known_hosts=hosts,pin=sha256(b"A").hexdigest())
            reg=b"desk.invalid ssh-ed25519 QQ==\n"
            def reply(out,err=b"",code=0):
                return subprocess.CompletedProcess([],code,out,err)
            for wrong in (b"",reg+reg,reg.replace(b"QQ",b"Qg"),b"@revoked "+reg):
                with patch.object(subprocess,"run",return_value=reply(wrong)) as run:
                    with self.assertRaises(PermissionError):
                        pbs_ssh.inspect_site(profile,"identity")
                    self.assertEqual(run.call_count,1)
            for bad in (reply(b"{}","warning"),reply(b"{}",code=1),reply(b"x"*17000),reply(b'{"id":1,"id":2}')):
                with patch.object(subprocess,"run",side_effect=[reply(reg),bad]):
                    with self.assertRaises((ConnectionError,ValueError)):
                        pbs_ssh.inspect_site(profile,"identity")
