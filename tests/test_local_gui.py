"""Exercise the real desktop bridge and consent screens with inert system ports."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright
import local_desktop
import studio_setup
from studio_projects import Projects
from test_studio_control import start
import test_studio_projects
import test_studio_runs


class Window(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()/"private"
        self.server = start(self, local_control=True)
        self.assist = local_desktop.Assistant(self.server.control, "alice", lambda:"alice")
        self.assist.state = self.state
        self.assist.setup = None
        self.assist.kit = dict(pin="a"*64, sha256="b"*64, bytes=1200, expanded=4000)
        self.token = self.server.control.issue("alice")
        self.port = self.enterContext(patch("local_port.Target")).return_value
        self.port.spec = dict(mode="sdf-refine", pin="a"*64, external_xtb=False)
        self.port.destination = self.port.peer = None
        self.port.stage.return_value = dict(action="install", confirmation="c"*64)
        self.port.install.return_value = dict(components=["python"], mode="sdf-refine")
        self.port.volumes.return_value = {}
        self.port.mount.side_effect = lambda control,owner,token,record,grants,verify: control.mount_local(
            owner, token, Projects(self.state, {}), {}, **grants, verify=verify)
        self.plan = dict(site=dict(id="fixture", software=dict(orca="/fixture/orca"),scratch_root="/scratch",
                                   work_root="/fixture/projects"),
                         storage={}, probe=dict(task="refine",status="unverified", items={}, checked="now"))
        self.port.verify.return_value = self.plan
        self.port.invoke.side_effect = lambda action,**kw: self.plan if action == "plan" else dict(
            site="fixture", mode="sdf-refine", request=dict(cores=4,memory_bytes=4 << 30,concurrent=1),
            storage={}, diagnosis=self.plan["probe"])

    def test_upgrade_rollback_reopens_only_the_verified_previous_site(self):
        token = self.token
        quick = dict(self.port.spec, mode="sdf-quick")
        version = "version-" + "1"*64
        before = dict(site="old", mode="sdf-quick", diagnosis={}, ledger="pool",
                      python="/compute/"+version+"/runtime/bin/python3.12")
        after = dict(before, mode="sdf-refine", site="new",
                     python=before["python"].replace(version, "version-"+"2"*64))
        self.assist.handle(token, dict(action="inspect"))
        self.port.spec = quick
        self.assist.configure(token, self.port, before, local_desktop.OFF, save=True)
        self.port.spec = dict(quick, mode="sdf-refine")
        self.assist.configure(token, self.port, after, dict(submit=True, publish=True), save=True)
        plan = dict(confirmation="c"*64, scope={"path":"/compute"}, pool={"instance":"pool"},
                    previous=dict(quick, version=version), active=dict(self.port.spec, version="version-"+"2"*64))
        self.port.invoke.side_effect = [plan, dict(state="rollback", active=version)]
        action = self.assist.handle(token, dict(action="rollback"))
        result = self.assist.handle(token, dict(action="confirm", key=action["key"], confirmed=True))
        self.assertNotIn("reason", result)
        reopened = local_desktop.Assistant(self.server.control, "alice", lambda:"alice")
        reopened.kit, reopened.state = self.assist.kit, self.state
        self.port.active_python.return_value = "/unrecorded/runtime/bin/python3.12"
        with self.assertRaisesRegex(ValueError, "site_changed"):
            reopened.handle(token, dict(action="reopen"))
        self.port.verify.assert_not_called()
        self.port.active_python.return_value = before["python"]
        result = reopened.handle(token, dict(action="reopen"))
        self.port.verify.assert_called_once_with(before)
        self.assertEqual(result["site"], "old")
        self.assertEqual(result["grants"], dict(submit=False, publish=False))
        self.port.active_python.return_value = after["python"]
        self.port.verify.side_effect = ValueError("site_changed")
        with self.assertRaisesRegex(ValueError, "site_changed"):
            reopened.handle(token, dict(action="reopen"))
        self.port.verify.assert_called_with(after)
        self.assertEqual(self.port.verify.call_count, 2)

    def test_old_desktop_requires_matching_pin_pool_destination_and_recheck(self):
        token, port = self.token, self.port
        current = dict(site="new", ledger="pool", mode="sdf-refine", diagnosis={}, python="/v2/python")
        old = dict(current, site="old", python="/v1/python")
        for change in ("ledger", "destination", "matching"):
            with self.subTest(change=change):
                self.assist.state = self.state/change
                self.state.mkdir(mode=0o700, exist_ok=True)
                port.destination = None
                port.spec = dict(port.spec, pin="a"*64)
                self.assist.configure(token, port, old, local_desktop.OFF, save=True)
                port.spec = dict(port.spec, pin="b"*64)
                if change == "destination":
                    port.destination = {"distro":"different"}
                record = dict(current, ledger="other") if change == "ledger" else current
                self.assist.configure(token, port, record, local_desktop.OFF, save=True)
                if change == "matching":
                    self.assertEqual(self.assist.reopen(token)["site"], "old")
                    port.verify.assert_called_once_with(old)
                else:
                    with self.assertRaisesRegex(ValueError, "changed"):
                        self.assist.reopen(token)
                    port.verify.assert_not_called()

    def rollback_fixture(self, old, new):
        port = self.port
        def entry(label):
            return dict(mode="sdf-quick" if label == "1" else "sdf-refine", external_xtb=False,
                        pin=label*64, version="version-"+label*64, confirmation=label*64)
        def save(item):
            port.spec = {k:item[k] for k in ("mode", "external_xtb", "pin")}
            record = dict(site=item["version"], mode=item["mode"], diagnosis={}, ledger="pool",
                          python="/compute/"+item["version"]+"/runtime/bin/python3.12")
            self.assist.configure(self.token, port, record, local_desktop.OFF, save=True)
        self.assist.handle(self.token, dict(action="inspect"))
        previous, active = entry(old), entry(new)
        if not (self.assist.state/"station.json").exists():
            save(previous)
        save(active)
        self.assist.kit.update(pin=active["pin"], previous_pin=previous["pin"])
        plan = dict(confirmation="c"*64, scope={"path":"/compute"}, pool={"instance":"pool"},
                    previous=previous, active=active)
        result = dict(state="rollback", active=previous["version"])
        port.invoke.side_effect = [plan, result]
        reviewed = self.assist.handle(self.token, dict(action="rollback"))
        return plan, result, dict(action="confirm", key=reviewed["key"], confirmed=True)

    def test_two_upgrades_return_to_the_actual_legacy_station(self):
        for new in ("2", "3"):
            plan, result, request = self.rollback_fixture("1", new)
            self.assertEqual(self.assist.handle(self.token, request), result)
            saved = local_desktop._station(self.state/"station.json")
            self.assertEqual(saved["spec"]["pin"], plan["previous"]["pin"])
            self.assertEqual(saved["record"]["site"], result["active"])
            self.assertEqual(saved["previous"]["spec"]["pin"], plan["active"]["pin"])
            self.assertIsNone(self.assist.target)
            self.assertIsNone(self.assist.record)
        self.port.verify.assert_not_called()

    def test_rollback_does_not_replace_an_unrelated_or_changed_station(self):
        for reason in ("receipt", "ledger", "destination", "version", "later_save"):
            with self.subTest(reason=reason):
                self.state.mkdir(mode=0o700, exist_ok=True)
                self.assist.state = self.state/reason
                self.port.destination = None
                plan, result, request = self.rollback_fixture("1", "2")
                path = self.assist.state/"station.json"
                if reason == "receipt":
                    result["active"] = "version-"+"9"*64
                elif reason == "ledger":
                    plan["pool"]["instance"] = "different"
                elif reason == "destination":
                    self.port.destination = {"distro":"different"}
                elif reason == "version":
                    plan["scope"]["path"] = "/different"
                else:
                    newer = local_desktop._station(path)
                    newer["record"]["site"] = "newer"
                    local_desktop.personal_site.write_record(path, dict(newer, digest=local_desktop.fingerprint(newer)))
                before = path.read_bytes()
                self.assist.handle(self.token, request)
                self.assertEqual(path.read_bytes(), before)

    def test_task_preview_reuse_scope_and_model_skip(self):
        def review(mode, modules=None):
            return self.assist.handle(self.token, dict(action="stage", mode=mode, xtb=False,
                                                        modules=modules or {}))
        with patch("local_port.Target") as create:
            result = review("model")
            create.assert_not_called()
        self.assertEqual(result["components"], [])
        self.assertFalse(result["compute_authority"])
        for mode in ("sdf-quick", "sdf-refine", "xyz-refine", "quick-upgrade"):
            with self.subTest(mode=mode):
                r = review(mode)["details"]
                self.assertEqual(r["needs_ensemble"], mode in ("quick-upgrade", "xyz-refine"))
                self.assertEqual("crest" in r["components"], mode.startswith("sdf"))
                self.assertEqual("obabel" in r["components"], mode.startswith("sdf"))
                self.assertEqual(bool(r["user_supplied"]), mode != "sdf-quick")
                self.assertEqual("openmpi" in r["components"], mode != "sdf-quick")
                self.assertEqual(r["missing"], r["components"])
                self.assertEqual(r["download_bytes"], 0)
                self.assertNotIn("orca", r["components"])
        ecd = review("quick-upgrade", {"ecd": True})["details"]
        self.assertIn("matplotlib", ecd["components"])
        self.assertNotIn("matplotlib", review("quick-upgrade")["details"]["components"])
        self.assertTrue(any("ecd" in t for t in ecd["templates"]))
        with self.assertRaises(ValueError):
            review("sdf-quick", {"ecd": True})
        self.port.stage.assert_not_called()
        self.port.install.assert_not_called()
        self.assertFalse(self.state.exists())
        self.state.mkdir(mode=0o700)
        (self.state / "station.json").touch()
        self.port.active_python.return_value = "registered"
        saved = dict(destination=None, spec=dict(self.port.spec, mode="sdf-quick"),
                     record=dict(python="registered"))
        with patch("local_desktop._station", return_value=saved), patch("local_desktop.private_directory"):
            info = review("sdf-refine")["details"]
            self.assertIn("crest", info["reuse"])
            self.assertNotIn("crest", info["missing"])
            self.assertIn("shermo", info["missing"])
            saved["destination"] = {"distro": "wrong"}
            self.assertFalse(review("sdf-refine")["details"]["reuse"])
            self.port.active_python.assert_called_once()

    def test_upgrade_gui_explains_no_sampling_and_separate_license(self):
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(6000)
        with patch("local_desktop.Assistant", return_value=self.assist):
            local_desktop.bind(page, self.server, "alice", lambda: "alice")
        self.enterContext(patch("studio_environment.discover", return_value=dict(
            platform="ubuntu", target="local", rows=[])))
        studio_setup.connect(page, self.server, "alice")
        page.click("#localAssist summary")
        page.click("[data-local=inspect]")
        page.select_option("#localMode", "quick-upgrade")
        page.check("[data-module=ecd]")
        expect(page.locator("#localXtb")).to_be_disabled()
        page.click("[data-local=stage]")
        for text in ("不重复采样", "0.0 MiB", "ORCA 7.0.0", "ecd.inp", "compute.tar.gz"):
            expect(page.locator("#localSummary")).to_contain_text(text)
        expect(page.locator("#localMode")).to_be_disabled()
        page.click("[data-local=cancel]")
        page.select_option("#localMode", "model")
        page.click("[data-local=stage]")
        expect(page.locator("#localStatus")).to_contain_text("仅使用桌面组件")
        expect(page.locator("#localReview")).to_be_hidden()
        self.port.stage.assert_not_called()

    def test_no_writes_without_same_session_and_unused_consent(self):
        def call(op, **kw):
            return self.assist.handle(self.token,dict(action=op,**kw))
        first = call("stage", mode="sdf-refine",xtb=False)
        call("cancel")
        with self.assertRaises(ValueError):
            call("confirm", key=first["key"], confirmed=True)
        self.port.stage.assert_not_called()
        first = call("stage", mode="sdf-refine",xtb=False)
        install = call("confirm", key=first["key"], confirmed=True)
        self.port.install.assert_not_called()
        with self.assertRaises(ValueError):
            call("confirm", key=first["key"], confirmed=True)
        self.port.install.assert_not_called()
        self.server.control.revoke(self.token)
        with self.assertRaises(PermissionError):
            call("confirm", key=install["key"], confirmed=True)
        self.port.install.assert_not_called()

    def test_stop_owns_only_its_mount_and_invalidates_pending_grants_even_offline(self):
        service, token = self.assist, self.token
        control = self.server.control
        service.handle(token, dict(action="inspect"))
        record = self.port.invoke("apply")
        grants = dict(submit=True, publish=True)
        service.configure(token, self.port, record, grants, save=True)
        previous = self.state/"station.json"
        original = previous.read_bytes()
        panel = control._runs["alice"]
        old = service.handle(token, dict(action="authorize", **grants))
        for owner in ("alice", "bob"):
            other = control.issue(owner)
            with self.assertRaises((ValueError, PermissionError)):
                service.handle(other, dict(action="stop"))
            control.revoke(other)
            self.assertEqual(control.local_grants("alice", token), grants)
        self.port.reset_mock()
        self.port.verify.side_effect = ValueError("low_space")
        self.assertEqual(service.handle(token, dict(action="stop"))["grants"], local_desktop.OFF)
        self.assertIs(control._runs["alice"], panel)
        self.assertFalse(panel.submit or panel.publish)
        with self.assertRaisesRegex(ValueError, "expired"):
            service.handle(token, dict(action="confirm", key=old["key"], confirmed=True))
        self.assertFalse(panel.verify(token, "publish", record))
        review = service.handle(token, dict(action="authorize", **local_desktop.OFF))
        stopped = service.handle(token, dict(action="confirm", key=review["key"], confirmed=True))
        self.assertEqual(stopped["state"], "stopped")
        self.assertEqual(self.port.method_calls, [])
        with self.assertRaisesRegex(ValueError, "low_space"):
            service.handle(token, dict(action="authorize", **grants))
        self.port.verify.side_effect = None
        next_review = service.handle(token, dict(action="authorize", **grants))
        self.assertFalse(panel.verify(token, "publish", record))
        self.assertEqual(control.local_grants("alice", token), local_desktop.OFF)
        service.handle(token, dict(action="confirm", key=next_review["key"], confirmed=True))
        self.assertEqual(control.local_grants("alice", token), grants)
        self.assertFalse(panel.verify(token, "publish", record))
        self.assertEqual(previous.read_bytes(), original)

    def test_replaced_window_cannot_stop_or_revoke_the_new_window(self):
        control = self.server.control
        self.state.mkdir(mode=0o700)
        new = control.issue("alice")
        grants = dict(submit=False, publish=True)
        for token in (self.token, new):
            control.mount_local("alice", token, Projects(self.state, {}), {}, **grants, verify=lambda *_: True)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.assist.handle(self.token, dict(action="stop"))
        control.revoke(self.token)
        self.assertEqual(control.local_grants("alice", new), grants)
        self.assertTrue(control._runs["alice"].publish)
        control.revoke(new)
        self.assertFalse(control._runs["alice"].publish)

    def test_windows_inventory_change_requires_another_selection_before_review(self):
        setup = self.assist.setup = Mock()
        first = dict(state="select", revision="1", reason="select", can_install=False,
                     options=[dict(name="Ubuntu", version=2)])
        setup.resume.return_value = first
        setup.inspect.return_value = dict(first, revision="2")
        self.assist.handle(self.token, dict(action="inspect"))
        request = dict(action="prepare", distro="Ubuntu")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.assist.handle(self.token, request)
        self.assertIsNone(self.assist.pending)
        setup.prepare.assert_not_called()
        setup.resume.return_value = setup.inspect.return_value
        self.assist.handle(self.token, dict(action="inspect"))
        dialog = self.assist.handle(self.token, request)
        setup.prepare.return_value = dict(state="ready", target=dict(distro="Ubuntu"))
        self.assist.handle(self.token, dict(action="confirm", key=dialog["key"], confirmed=True))
        setup.prepare.assert_called_once_with("Ubuntu", confirmed=True, expected=setup.inspect.return_value)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.assist.handle(self.token, request)

    def test_windows_unknown_registration_needs_explicit_selection_in_wizard(self):
        setup = self.assist.setup = Mock()
        facts = dict(state="select", revision="1", reason="Check registration", can_install=False,
                     pending="registering", options=[dict(name="Ubuntu", version=2)])
        setup.resume.return_value = setup.inspect.return_value = facts
        setup.prepare.return_value = dict(state="ready", target=dict(distro="Ubuntu"))
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(6000)
        with patch("local_desktop.Assistant", return_value=self.assist):
            local_desktop.bind(page, self.server, "alice", lambda: "alice")
        self.enterContext(patch("studio_environment.discover", return_value=dict(
            platform="windows", target="local", rows=[])))
        studio_setup.connect(page, self.server, "alice")
        page.click("#localAssist summary")
        page.click("[data-local=inspect]")
        button = page.locator("[data-local=prepare]")
        expect(button).to_be_visible()
        expect(button).to_be_disabled()
        expect(page.locator("#localDistro")).to_have_value("")
        page.select_option("#localDistro", "Ubuntu")
        button.click()
        expect(page.locator("#localSummary")).to_contain_text("Ubuntu")
        setup.prepare.assert_not_called()
        page.check("#localConsent")
        page.click("[data-local=confirm]")
        expect(page.locator("#localOptions")).to_be_visible()
        setup.prepare.assert_called_once_with("Ubuntu", confirmed=True, expected=facts)
        self.port.stage.assert_not_called()

    def test_retained_version_requires_new_consent_and_site_check(self):
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(6000)
        with patch("local_desktop.Assistant", return_value=self.assist):
            local_desktop.bind(page, self.server, "alice", lambda:"alice")
        self.enterContext(patch("studio_environment.discover", return_value=dict(
            platform="ubuntu", target="local", rows=[])))
        studio_setup.connect(page, self.server, "alice")
        page.click("#localAssist summary")
        def click(action):
            page.click('[data-local="'+action+'"]')
            expect(page.locator("[data-local=inspect]")).to_be_enabled()
        def approve():
            expect(page.locator("[data-local=confirm]")).to_be_disabled()
            page.check("#localConsent")
            click("confirm")
        old = "d"*64
        version = "version-" + old
        removed = dict(record=dict(version=version), identity="e"*64)
        plan = dict(action="reactivate", removed=removed, resume_from=old,
                    confirmation="f"*64, peak_extra_bytes=16 << 20)
        self.port.stage.return_value = plan
        click("inspect")
        page.select_option("#localMode", "sdf-refine")
        click("stage")
        approve()
        summary = page.locator("#localSummary")
        expect(summary).to_contain_text(version)
        expect(summary).to_contain_text("16.0 MiB")
        expect(page.locator("#localWhat")).to_contain_text("重新激活")
        click("cancel")
        self.port.install.assert_not_called()
        click("stage")
        approve()
        approve()
        self.port.install.assert_called_once_with(plan)
        expect(summary).to_contain_text(version)
        expect(page.locator("#localStatus")).to_contain_text("重开已保存站点")
        expect(page.locator("#localGrants")).to_be_hidden()
        self.port.mount.assert_not_called()
        self.port.invoke.side_effect = [dict(operation="uninstall", active=removed["record"],
            removed=removed, delete_user_files=False, keep=["projects", "ledger"], confirmation="a"*64),
            ValueError("activation_changed")]
        click("uninstall")
        expect(summary).to_contain_text("上次移除的登记")
        expect(summary).to_contain_text("projects · ledger")
        approve()
        expect(page.locator("#localStatus")).to_contain_text("保留原文件")
        expect(page.locator("#localReview")).to_be_hidden()
        self.port.mount.assert_not_called()

    def test_privileged_binding_only_in_wizard_license_and_revoke_on_navigation(self):
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch()
        try:
            page = browser.new_page()
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror",lambda err: errors.append(str(err)))
            with patch("local_desktop.Assistant",return_value=self.assist):
                local_desktop.bind(page,self.server,"alice",lambda:"alice")
            self.enterContext(patch("studio_environment.discover",return_value=dict(
                platform="ubuntu",target="local",rows=[])))
            self.enterContext(patch("local_refine.plan_refine")).return_value.summary.return_value = dict(
                orca="7.0.0", mpi="4.1.8", target="native", accepted="linux.tar.xz", chemistry=False)
            license_port = self.enterContext(patch("local_refine.apply_refine", return_value={"communication":"ok"}))
            studio_setup.connect(page, self.server, "alice")
            page.click("#localAssist summary")
            def click(name):
                page.click('[data-local="'+name+'"]')
                expect(page.locator("[data-local=inspect]")).to_be_enabled()
            def approve():
                self.assertTrue(page.is_visible("#localReview"),page.inner_text("#localStatus"))
                expect(page.locator("[data-local=confirm]")).to_be_disabled()
                page.check("#localConsent")
                click("confirm")
            click("inspect")
            page.select_option("#localMode","sdf-refine")
            click("stage")
            approve()
            self.port.install.assert_not_called()
            approve()
            self.port.install.assert_called_once()
            click("reuse")
            expect(page.locator("#localSummary")).to_contain_text("4.1.8")
            license_port.assert_not_called()
            approve()
            license_port.assert_called_once()
            click("plan")
            self.port.mount.assert_not_called()
            approve()
            self.assertTrue(self.port.mount.called, page.inner_text("#localStatus"))
            panel = self.server.control._runs["alice"]
            self.assertFalse(panel.submit or panel.publish)
            click("water")
            expect(page.locator("#localSummary")).to_contain_text("4096.0 MiB")
            click("cancel")
            self.assertEqual([c.args[0] for c in self.port.invoke.call_args_list],["plan","apply"])
            page.check("#grantSubmit")
            click("authorize")
            approve()
            panel = self.server.control._runs["alice"]
            self.assertTrue(panel.submit)
            self.assertFalse(panel.publish)
            expect(page.locator("#localSubmitState")).to_contain_text("已授权")
            expect(page.locator("#localPublishState")).to_contain_text("已关闭")
            page.check("#grantPublish")
            click("authorize")
            expect(page.locator("#grantPublish")).to_be_disabled()
            expect(page.locator("#localPublishState")).to_contain_text("已关闭")
            self.port.reset_mock()
            self.port.verify.side_effect = OSError("offline")
            click("stop")
            expect(page.locator("#localReview")).to_be_hidden()
            expect(page.locator("#grantSubmit")).not_to_be_checked()
            expect(page.locator("#grantPublish")).not_to_be_checked()
            expect(page.locator("#localStatus")).to_contain_text("已有作业未取消")
            self.assertEqual(self.port.method_calls, [])
            self.assertFalse(panel.submit or panel.publish)
            page.click("#langToggle")
            expect(page.locator("#localSubmitState")).to_contain_text("disabled")
            expect(page.locator("#localPublishState")).to_contain_text("disabled")
            self.port.verify.side_effect = None
            page.check("#grantSubmit")
            click("authorize")
            pending = []
            page.route("**/api/sites", lambda route: pending.append(route), times=1)
            page.check("#localConsent")
            with page.expect_request("**/api/sites"):
                page.click("[data-local=confirm]")
            expect(page.locator("#localSubmitState")).to_contain_text("enabled")
            click("stop")
            self.assertFalse(self.server.control._runs["alice"].submit)
            with page.expect_response("**/api/sites"):
                pending[0].continue_()
            expect(page.locator("#status")).to_contain_text("No registered sites")
            expect(page.locator("#localSubmitState")).to_contain_text("disabled")
            page.check("#grantSubmit")
            click("authorize")
            approve()
            panel = self.server.control._runs["alice"]
            self.assertTrue(panel.submit)
            self.assertFalse(panel.publish)
            page.reload()
            expect(page.locator("#environment")).to_be_visible()
            expect(page.locator("#localGrantState")).to_be_hidden()
            expect(page.locator("#status")).to_contain_text("没有已登记")
            self.assertFalse(panel.submit)
            self.assertFalse(errors)
        finally:
            browser.close()


class RunGate(test_studio_projects.Fixture):
    def _stop_fixture(self):
        body = test_studio_projects.sample()
        response = self.call("projects/plan", body)
        project = self.call("projects/create", test_studio_projects.approve(response,body), status=201)
        self.run = "e"*32
        self.engine = Mock()
        self.engine.ledger_identity.return_value = "c"*32
        self.control.mount_local("alice", self.token, self.control._projects["alice"],
                                 {"desk":lambda _:self.engine}, submit=True, publish=True, verify=lambda *_:True)
        plan = self.call("runs/project/"+project["project_id"])
        self.intent = {k:plan[k] for k in ("project_id","freeze_id","key","candidates")}
        self.intent["confirm"] = True
        service = local_desktop.Assistant(self.control, "alice", lambda:"alice")
        return lambda: service.handle(self.token, dict(action="stop"))

    def test_stop_during_identity_check_never_dispatches(self):
        stop = self._stop_fixture()
        self.engine.ledger_identity.side_effect = lambda: (stop(), "c"*32)[1]
        self.call("runs", self.intent, status=409)
        self.engine.call.assert_not_called()
        self.assertEqual(self.call("runs")["runs"], [])

    def test_stop_while_waiting_for_admission_keeps_returned_receipt(self):
        stop = self._stop_fixture()
        def reply(action, **kw):
            if action == "admit":
                stop()
            return test_studio_runs.Runs.dispatch(self, action, **kw)
        self.engine.call.side_effect = reply
        result = self.call("runs", self.intent, status=202)
        self.assertEqual(result["run_id"], self.run)
        self.assertFalse(result["submit"])
        self.call("runs", self.intent, status=409)
        self.assertEqual(self.call("runs/key/"+self.intent["key"])["run_id"], self.run)
        self.assertEqual([c.args[0] for c in self.engine.call.call_args_list], ["admit","query"])

    def test_stop_while_waiting_for_missing_reply_retains_unconfirmed_intent(self):
        from managed_contract import ChannelError
        stop = self._stop_fixture()
        def reply(action, **kw):
            if action == "admit":
                stop()
                raise ChannelError("operation_unknown")
            return test_studio_runs.Runs.dispatch(self, action, **kw)
        self.engine.call.side_effect = reply
        self.call("runs", self.intent, status=503)
        self.assertIsNone(self.call("runs")["runs"][0]["run_id"])
        self.call("runs", self.intent, status=409)
        self.assertEqual(self.call("runs/key/"+self.intent["key"])["run_id"], self.run)
        self.assertEqual([c.args[0] for c in self.engine.call.call_args_list], ["admit","query"])
        self.assertEqual([c.kwargs["origin_instance"] for c in self.engine.call.call_args_list], ["c"*32]*2)

    def test_recheck_edited_project_not_just_the_default_request(self):
        service = local_desktop.Assistant(self.control, "alice", lambda:"alice")
        port = Mock()
        record = dict(site="desk", mode="sdf-quick", diagnosis={})
        service.configure(self.token, port, record, dict(submit=True, publish=False))
        verify = port.mount.call_args.args[-1]
        port.verify.return_value = dict(limits=dict(affinity_cores=6, available_bytes=18<<30, reserve_bytes=2<<30),
                                        storage=dict(work=1,output=2,scratch=3))
        request = dict(v5=dict(cores=8,orca_maxcore_mb=1024), memory_bytes=24<<30, concurrent=1)
        project = dict(site="desk", plan=dict(budget=request, source=dict(candidates=["a","b"])))
        self.assertFalse(verify(self.token, "admit", project))
        request["v5"]["cores"]=4
        request["memory_bytes"]=12<<30
        self.assertTrue(verify(self.token, "admit", project))
        port.volumes.assert_called_once_with(dict(work=2,output=4,scratch=6))
        self.assertFalse(verify(self.token, "publish", project))

    def test_preflight_rejects_before_intent_then_one_admission_and_read_only_restart(self):
        control = self.control
        body = test_studio_projects.sample()
        response = self.call("projects/plan", body)
        project = self.call("projects/create",test_studio_projects.approve(response,body), status=201)
        engine = Mock()
        engine.ledger_identity.return_value = "c" * 32
        engine.call.side_effect = lambda *a,**kw: test_studio_runs.Runs.dispatch(self,*a,**kw)
        self.run = "e"*32
        check = Mock(return_value=False)
        control.mount_local("alice",self.token,control._projects["alice"],{"desk":lambda _:engine},
                            submit=True,publish=False,verify=check)
        plan = self.call("runs/project/"+project["project_id"])
        self.intent = {k:plan[k] for k in ("project_id","freeze_id","key","candidates")}
        self.intent["confirm"] = True
        self.call("runs",self.intent,status=409)
        engine.call.assert_not_called()
        engine.ledger_identity.assert_not_called()
        self.assertFalse(self.call("runs")["runs"])
        check.return_value=True
        self.call("runs",self.intent,status=202)
        self.call("runs",self.intent,status=202)
        self.assertEqual([c.args[0] for c in engine.call.call_args_list],["admit","query"])
        engine.ledger_identity.assert_called_once_with()
        self.assertEqual(engine.call.call_args_list[0].kwargs["origin_instance"], "c" * 32)
        control.revoke(self.token)
        self.token=control.issue("alice")
        self.assertFalse(self.call("runs")["submit"])
        self.call("runs",self.intent,status=409)
        self.assertEqual(self.call("runs/key/"+self.intent["key"])["run_id"],self.run)
        self.assertEqual(engine.call.call_count,3)
