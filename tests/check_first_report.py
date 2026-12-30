"""Replay first reports through a verified, installed INTERNAL-TEST desktop.

Run using the image's own interpreter with -ISB -X utf8. The host injects a
disposable station, synthetic tool replies and a test-only process boundary.
No permission, endpoint or computation is imported from a user's settings.
"""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile


def sha(body):
    return hashlib.sha256(body).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def port(case, events):
    """Simulate only provisioning and machine capabilities. Use the real local engine."""
    from local_compute import components
    from studio_projects import Projects, Site
    from test_plan_budget import LIMITS, REQUEST

    class Station:
        peer = destination = None

        def __init__(self, kit, destination, state, mode, xtb):
            assert kit and not destination and not xtb
            self.spec = dict(pin=kit["pin"], mode=mode, external_xtb=xtb)
            self.ensembles = {}
            self.profile = dict(site=case.site, limits=LIMITS, storage=dict(work=100, output=100, scratch=100),
                                probe=dict(task="quick" if mode == "sdf-quick" else "refine",
                                           checked="synthetic", status="unverified", items={}))
            self.record = dict(site="desk", mode=mode, request=dict(REQUEST, concurrent=1),
                               storage=self.profile["storage"], ledger=case.ledger._store.instance,
                               python=sys.executable, diagnosis=self.profile["probe"])

        def stage(self):
            events.append("stage")
            return dict(action="install", components=components(self.spec["mode"], False), confirmation="a"*64)

        def install(self, plan):
            assert plan["confirmation"] == "a"*64
            events.append("install")
            return dict(mode=self.spec["mode"], components=plan["components"])

        def volumes(self, storage):
            assert storage
            return {}

        def active_python(self):
            return sys.executable

        def invoke(self, action, **kwargs):
            events.append(action)
            if action == "plan":
                return self.profile
            assert action == "apply" and kwargs["confirmed"] and kwargs["plan"] == self.profile
            return self.record

        def verify(self, record):
            assert record == self.record
            return self.profile

        def mount(self, control, owner, token, record, grants, verify):
            self.verify(record)
            case.site_info = Site(lambda: case.site, LIMITS, REQUEST, ensembles=self.ensembles)
            projects = Projects(case.state, {"desk": case.site_info})
            control.mount_local(owner, token, projects, {"desk": case.adapter}, **grants, verify=verify)

    return Station


def configure(wizard, mode, events):
    from playwright.sync_api import expect

    def click(action):
        wizard.click("[data-local=" + action + "]")
        expect(wizard.locator("[data-local=inspect]")).to_be_enabled()
        assert "error" not in wizard.locator("#localStatus").get_attribute("class"), wizard.inner_text("#localStatus")

    def approve():
        expect(wizard.locator("[data-local=confirm]")).to_be_disabled()
        wizard.check("#localConsent")
        click("confirm")

    wizard.click("#localAssist summary")
    click("inspect")
    wizard.select_option("#localMode", mode)
    click("stage")
    assert not events
    approve()
    assert events == ["stage"]
    approve()
    assert events == ["stage", "install"]
    if mode != "sdf-quick":
        click("reuse")
        approve()
    click("plan")
    assert events[-1] == "plan"
    approve()
    assert events[-1] == "apply"
    if mode == "quick-upgrade":
        click("ensemble")
        approve()
    expect(wizard.locator("#localSubmitState")).to_contain_text("已关闭")
    expect(wizard.locator("#localPublishState")).to_contain_text("已关闭")
    wizard.check("#grantSubmit")
    wizard.check("#grantPublish")
    click("authorize")
    approve()
    expect(wizard.locator("#localSubmitState")).to_contain_text("已授权")
    wizard.select_option("#site", "desk")


def inspect_download(model, bundle, project, manifest, output, quick):
    from playwright.sync_api import expect
    sample, = manifest["samples"]
    assert manifest["inputs"]["prediction"] is True and not sample["paired"]
    assert sample["shift_status"] == ("disabled" if quick else "theory_only")
    version = manifest["version"]
    prefix = f"report-{sample['sample']}-{version}"
    expected = {"诊断报告.html": sample["report"]}
    expected.update({p.split("/", 1)[1]: p for p in manifest["attachments"].values()
                     if p.startswith(sample["sample"] + "/")})
    folder = output / prefix
    lines = []
    with zipfile.ZipFile(bundle) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == sorted(prefix + "/" + k for k in [*expected, "report.sha256"])
        for name, source in sorted(expected.items()):
            data = z.read(prefix + "/" + name)
            assert data == (project / "results" / version / source).read_bytes()
            assert sha(data) == manifest["files"][source]["sha256"]
            lines.append(sha(data) + "  " + name + "\n")
        inventory = "".join(lines).encode()
        assert z.read(prefix + "/report.sha256") == inventory
        z.extractall(output)
    model.reload()
    model.click("#tab2")
    status = model.locator("#bundledInventoryStatus")
    model.set_input_files("#reportZip", bundle)
    expect(status).to_have_attribute("data-state", "match")
    expect(model.locator("#reportZipDigest")).to_have_text(sha(bundle.read_bytes()))
    expect(model.locator("#reportFrame")).to_be_hidden()
    model.set_input_files("#reportFolder", folder)
    expect(model.locator("#reportCheck")).to_have_attribute("data-state", "ready")
    expect(status).to_have_attribute("data-state", "match")
    model.set_input_files("#reportFile", folder / "诊断报告.html")
    expect(model.locator("#reportCheck")).to_have_attribute("data-state", "page")
    model.set_input_files("#sourceInventory", dict(name="report.sha256", mimeType="text/plain", buffer=inventory))
    expect(model.locator("#inventoryStatus")).to_have_attribute("data-state", "page-match")
    expect(model.locator("#inventoryStatus")).to_contain_text("附件未核对")
    expect(model.locator("#reportFrame")).to_be_hidden()
    model.screenshot(path=output / "single-page.png")
    return dict(version=version, files=len(expected), zip_sha256=sha(bundle.read_bytes()),
                prediction=True, shift_status=sample["shift_status"],
                inventory_sha256=sha(inventory), paired=False, page="page-match", folder="match", zip="match")


def exercise(model, wizards, case, mode, source, output):
    from playwright.sync_api import expect
    from portable_archive import read_zip
    from test_studio_sample_flow import SampleBrowser
    import report_store
    events = []
    quick = mode == "sdf-quick"
    upgrade = mode == "quick-upgrade"
    case.enterContext(patch("local_desktop.WindowsSetup", return_value=None))
    case.enterContext(patch("local_port.Target", port(case, events)))
    case.enterContext(patch("studio_environment.discover", return_value=dict(platform="ubuntu", target="local", rows=[])))
    chooser = case.enterContext(patch("local_port.choose_archive", return_value=source.get('job')))
    case.enterContext(patch("local_refine.plan_refine")).return_value.summary.return_value = dict(
        orca="7.0.0", mpi="4.1.8", target="native", accepted="synthetic", chemistry=False)
    license_port = case.enterContext(patch("local_refine.apply_refine", return_value={"communication": "ok"}))
    original = read_zip(case.bundle)
    model.click("#skipSetup")
    model.set_input_files("#customFiles", [
        dict(name=k + ".sdf", mimeType="chemical/x-mdl-sdfile", buffer=original[f"inputs/{k}.sdf"].encode())
        for k in "AB"])
    expect(model.locator("#variants .card")).to_have_count(2)
    model.click(".task-panel details > summary")
    if quick:
        model.select_option("#conformer_weight", "gfn2_energy")
    else:
        model.select_option("#task_preset", "standard_nmr")
    with model.expect_download() as item:
        model.click("#exportZipBtn")
    raw = item.value.path().read_bytes()
    assert read_zip(raw)["studio_export.json"] and read_zip(raw)["inputs/A.sdf"] == original["inputs/A.sdf"]
    model.click("#openEnvironment")
    expect(model.locator("#environmentHint")).not_to_have_text("")
    page, = wizards
    page.set_default_timeout(15000)
    configure(page, mode, events)
    assert chooser.call_count == int(upgrade) and license_port.call_count == int(not quick)
    if upgrade:
        page.select_option("#ensemble", "gfn2-" + source['digest'][:12])
    page.set_input_files("#bundle", dict(name="synthetic.zip", mimeType="application/zip", buffer=raw))
    with page.expect_response("**/api/projects/plan") as planned:
        page.click("#plan")
    assert planned.value.status == 200, planned.value.text()[:150]
    expect(page.locator("#confirm")).to_be_visible()
    for name in ("acceptChanges", "acceptConcurrency", "confirm"):
        if page.locator("#" + name).is_visible():
            page.check("#" + name)
    with page.expect_response("**/api/projects/create") as created:
        page.click("#create")
    assert created.value.status == 201, created.value.text()[:150]
    project = created.value.json()
    assert project["peaks"] == 0
    origin = project["plan"]["source"]
    assert origin["kind"] == ("verified_ensemble" if upgrade else "new_sampling")
    if upgrade:
        assert origin["sha256"] == source['digest']
    page.click("#openTasks")
    expect(page.locator("#submitRun")).to_be_disabled()
    case.launch.assert_not_called()
    page.check("#runConfirm")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/runs")) as submitted:
        page.click("#submitRun")
    assert submitted.value.status == 202, submitted.value.text()[:150]
    case.bind(project, submitted.value.json())
    expect(page.locator("#runId")).to_have_text(case.run_id)
    if quick:
        case.complete()
    elif upgrade:
        with patch("sampling.sample", side_effect=AssertionError("Repeated sampling")) as sample:
            SampleBrowser.finish_locally(case)
            sample.assert_not_called()
    else:
        SampleBrowser.finish_locally(case)
    page.click("#refreshRun")
    expect(page.locator("#prediction")).to_be_checked()
    expect(page.locator("#prediction")).to_be_disabled()
    expect(page.locator("#publish")).to_be_enabled()
    page.click("#publish")
    expect(page.locator("#runActionScope")).to_contain_text(case.run_id)
    with page.expect_response("**/publish", timeout=60000) as publication:
        page.click("#runProceed")
    assert publication.value.status == 200, publication.value.text()[:150]
    manifest = report_store.latest(case.project)
    assert manifest["version"] == publication.value.json()["delivery"]["source"]
    page.screenshot(path=output / "published.png", full_page=True)
    if quick:
        import quick_upgrade
        source["job"] = case.project / "job.json"
        converted, freeze = quick_upgrade.read(source["job"])
        assert freeze == project["freeze_id"]
        source["digest"] = converted["sha256"]
    with page.expect_popup() as popup:
        page.click("#openReport")
    report = popup.value
    report.click("#reportPackage")
    expect(report.locator("#packageDetail")).to_contain_text(manifest["version"])
    with report.expect_download() as downloaded:
        report.click("#packageAccept")
    bundle = output / "report.zip"
    downloaded.value.save_as(bundle)
    report.close()
    result = inspect_download(model, bundle, case.project, manifest, output, quick)
    assert case.before == case.counts()
    result.update(mode=mode, sites=events, run=case.run_id, freeze=project["freeze_id"],
                  origin=origin["kind"], candidates=[row["id"] for row in origin["candidates"]],
                  fake_launches=case.launch.call_count, real_processes=subprocess.Popen.call_count,
                  calls=case.calls, reused=source['digest'] if quick or upgrade else None)
    assert result["candidates"] == ["A", "B"] and result["real_processes"] == 0
    return result


def main(image, output):
    assert __debug__ and sys.flags.dont_write_bytecode and sys.flags.no_site and sys.flags.isolated
    assert Path(sys.executable).resolve().is_relative_to(image / "runtime")
    tag = read(image / "INTERNAL-TEST.json")
    assert tag["build"] == "INTERNAL-TEST" and tag["production_release"] is False and not tag["pbs_sites"]
    output.mkdir()
    with tempfile.TemporaryDirectory(prefix="report-smoke-", ignore_cleanup_errors=True) as tmp, ExitStack() as folders:
        home = Path(tmp).resolve()
        os.environ.update(USERPROFILE=tmp, HOME=tmp, LOCALAPPDATA=tmp, APPDATA=tmp, MPLCONFIGDIR=tmp,
                          OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        assert Path.home().resolve() == home
        sys.path.insert(0, str(image / "app"))
        import desktop_bootstrap
        profile = desktop_bootstrap.prepare()
        import desktop_host
        # managed_host_case prefers the parent of its own directory for a
        # detached fixture. Copy test scripts only, so it cannot find source
        # tree versions of the app in place of the installed modules.
        scripts = home / "tests"
        scripts.mkdir()
        for test in Path(__file__).resolve().parent.glob("*.py"):
            shutil.copyfile(test, scripts / test.name)
        sys.path.append(str(scripts))
        from test_studio_delivery import DeliveryFixture
        import local_desktop
        import nmrflow
        import studio_engine
        import report_store
        for module in (local_desktop, nmrflow, studio_engine, report_store, desktop_host):
            assert Path(module.__file__).resolve().is_relative_to(image / "app")
        class Exercise(DeliveryFixture):
            # Retain the real first project at its frozen path across desktop
            # restarts. Other fixture state, especially grants, ends each time.
            def enterContext(self, manager):
                if isinstance(manager, tempfile.TemporaryDirectory):
                    return folders.enter_context(manager)
                return super().enterContext(manager)

        source = {}
        results = []
        for mode in ("sdf-quick", "quick-upgrade", "sdf-refine"):
            dest = output / mode
            dest.mkdir()
            print("Preparing", mode, flush=True)
            errors = []

            def observe(ctx, origin):
                ctx.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
                ctx.on("response", lambda r: errors.append("Non-local response") if
                       r.url.startswith(("http:", "https:")) and not r.url.startswith(origin + "/") else None)

            with desktop_host.session(home / "downloads", observe=observe) as (model, wizards, _):
                case = Exercise()
                try:
                    case.setUp()
                    result = exercise(model, wizards, case, mode, source, dest)
                    case.tearDown()
                finally:
                    case.doCleanups()
            assert not errors, errors
            results.append(result)
            print(json.dumps(result), flush=True)
            (dest / "receipt.json").write_text(json.dumps(result, indent=2), "utf8")
        assert results[0]["reused"] == results[1]["reused"]
        assert len({r["run"] for r in results}) == len({r["freeze"] for r in results}) == 3
        data = dict(commit=tag["commit"], platform=profile["platform"], desktop=tag["desktop"],
                    script=sha(Path(__file__).read_bytes()), synthetic=True, results=results)
        (output / "result.json").write_text(json.dumps(data, indent=2), "utf8")


if __name__ == "__main__":
    main(*(Path(v).resolve() for v in sys.argv[1:]))
