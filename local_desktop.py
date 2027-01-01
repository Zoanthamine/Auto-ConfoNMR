"""Window-bound preparation and grants. No endpoint in the workbench or report."""
import json
import hashlib
import os
from pathlib import Path
import re
import secrets
from time import monotonic

import download_sources
import local_compute
import local_port
import local_provision
import local_refine
import local_refine_mpi
from local_windows import WindowsSetup, REASONS
from local_windows_native import checked, private_directory, require
import personal_site
import settings_transfer
from site_probes import fingerprint


HINT = {
    "missing_kit":"请重新打开含匹配 compute.tar.gz 的已核准离线包。",
    "ledger_recovery":"原台账无法确认是完整的 v3，请保留原库并先恢复或升级。",
    "active_work":"存在活动或状态不明的作业，请在任务历史核实状态。",
    "activation_changed":"激活登记、移除记录或台账已变化。请保留原文件，重新检查本机并复核当前版本。",
    "site_changed":"安装、工具、模板或个人设置已变化，请重新诊断并核准新计划。",
    "low_space":"请检查计算盘可用空间，包括解压、回退和运行空间。",
    "low_memory_or_cpu":"当前 CPU 或内存不足，请释放资源并复检。",
    "budget_changed":"可用资源已变化，请重新预览。原科学参数未改变。",
    "expired":"本次确认已失效，请重新打开向导并复核。",
    "no_previous":"找不到已核实的旧版本，请重开原离线包。",
    "dialog":"无法打开文件选择器，请使用图形桌面。",
    "cancelled":"已取消，可以稍后继续。",
}
OFF = dict(submit=False, publish=False)


def _station(path):
    require(checked(path).st_size <= 2 * 131072, "changed")
    data = json.loads(path.read_bytes(), object_pairs_hook=personal_site._unique_fields)
    digest = data.pop("digest")
    require(fingerprint(data) == digest, "changed")
    return data


def _same_pool(current, other):
    return (current["destination"] == other["destination"]
            and current["record"]["ledger"] == other["record"]["ledger"])


def requirements(choice, xtb, modules):
    """Use the same task requirements as the project and the target runtime."""
    from site_doctor import task_needs
    tasks = {"model": "model", "sdf-quick": "quick", "xyz-refine": "refine-xyz",
             "sdf-refine": "refine", "quick-upgrade": "refine-xyz"}
    require(choice in tasks and type(modules) is dict and
            set(modules) <= {"ecd", "noe", "spectra", "coupling"}, "target")
    mode = "xyz-refine" if choice == "quick-upgrade" else choice
    needs = task_needs(tasks[choice], modules, with_sdf=mode.startswith("xyz"),
                       project_report=mode != "model")
    if mode.endswith("-refine") and "matplotlib" not in needs["packages"]:
        mode = mode.replace("-refine", "-core-refine")
    components = local_compute.components(mode, xtb)
    if mode != "model":
        require(set(needs["packages"] + needs["tools"]) <= set(components) | {"orca"}, "missing_kit")
    return dict(choice=choice, mode=mode, modules=modules, templates=list(needs["templates"]),
                components=components, needs_ensemble=mode.startswith("xyz"),
                user_supplied=["ORCA 7.0.0"] if "orca" in needs["tools"] else [],
                download_bytes=0, compute_authority=False, production_release=False)


def existing(state, target):
    """A registration can suggest reuse. Only the target can approve its files."""
    path = state / "station.json"
    if not os.path.lexists(path):
        return []
    private_directory(state)
    saved = _station(path)
    spec = saved["spec"]
    if saved["destination"] != target.destination or spec["pin"] != target.spec["pin"]:
        return []
    try:
        if target.active_python() != saved["record"]["python"]:
            return []
    except (OSError, ValueError, RuntimeError):
        return []
    return local_compute.components(spec["mode"], spec["external_xtb"])


def _save_station(path, data):
    # Keep one previous activation alongside the latest one. An interrupted rollback
    # cannot leave a separate desktop pointer out of sync with the Linux journal.
    if os.path.lexists(path):
        current = _station(path)
        previous = current.pop("previous", None)
        for other in (current, previous):
            if (other and _same_pool(data, other)
                    and data["record"]["python"] != other["record"]["python"]):
                data["previous"] = other
                break
    saved = dict(data, digest=fingerprint(data))
    require(len(json.dumps(saved)) <= 2 * 131072, "changed")
    personal_site.write_record(path, saved)


def _restore_station(path, target, record, kit, plan, result):
    """Keep the active site at the top level for older desktops and later upgrades."""
    old = plan["previous"]
    require(result["state"] == "rollback" and result["active"] == old["version"]
            and old["pin"] in (kit["pin"], kit.get("previous_pin"))
            and plan["active"]["pin"] == kit["pin"], "site_changed")
    private_directory(path.parent)
    with personal_site.locked(path.with_suffix(".lock")):
        current = _station(path)
        previous = current.get("previous")
        require(previous and _same_pool(current, previous) and current["record"] == record
                and current["spec"] == target.spec and current["destination"] == target.destination
                and record["ledger"] == plan["pool"]["instance"], "site_changed")
        for saved, activation in ((current, plan["active"]), (previous, old)):
            python = plan["scope"]["path"] + "/" + activation["version"] + "/" + local_compute.PYTHON
            require(saved["record"]["python"] == python and saved["record"]["mode"] == activation["mode"]
                    and saved["spec"] == {k:activation[k] for k in ("pin", "mode", "external_xtb")},
                    "site_changed")
        _save_station(path, previous)


class Assistant:
    def __init__(self, control, owner, identify):
        self.control, self.owner, self.identify = control, owner, identify
        self.state = Path.home()/"Auto-ConfoNMR-local"
        self.sources = download_sources.Sources()
        self.setup = WindowsSetup(self.state, sources=self.sources) if os.name == "nt" else None
        self.source_view = None
        self.settings_root = None
        self.diagnosis = None
        self.kit = local_port.package()
        self.destination = self.target = self.record = self.pending = None
        self.epoch = 0
        self.token = None
        self.host_revision = None

    def guard(self, token):
        require(self.identify() == self.owner, "changed")
        self.control.desktop_guard(self.owner, token)

    def invalidate(self, token):
        self.diagnosis = None
        self.epoch += 1
        self.control.local_grants(self.owner, token, stop=True)

    def stop(self, token):
        # The window can relinquish its own grants even when the site is offline.
        # Keep the mounted engine so existing attempts can still be reconciled.
        grants = self.control.local_grants(self.owner, token, stop=True)
        require(grants is not None, "expired")
        self.epoch += 1
        self.pending = None
        return dict(state="stopped", grants=grants)

    def review(self, token, action, details, callback):
        key = secrets.token_hex(32)
        self.pending = (token, key, monotonic()+600, callback)
        return dict(state="review", action=action, details=details, key=key)

    def inspect(self):
        status = (self.setup.resume() if self.setup else
                  dict(state="ready", reason="Ubuntu Linux", options=[]))
        self.host_revision = status.get("revision")
        return dict(state="inspect", host=status, model="ready", verification="unverified",
                    sources=self.source_status(),
                    kit={k:v for k,v in self.kit.items() if k != "archive"} if self.kit else None,
                    saved=(self.state/"station.json").is_file())

    def source_status(self):
        current = self.sources.inspect()
        if self.source_view is None:
            self.source_view = current
        return dict(current, windows=bool(self.setup), kit=bool(self.kit),
                    changed=bool(self.source_view and self.source_view["revision"] != current["revision"]))

    def source_snapshot(self):
        snap = self.sources.load()
        current = snap.summary()
        if self.source_view is None:
            self.source_view = current
        require(self.source_view["revision"] == current["revision"], "sources_changed")
        return snap

    def source_action(self, token, choice):
        """No launcher, network request or site probe is needed to review a source."""
        current = self.source_status()
        if choice == "folder":
            self.sources.open_folder()
        if choice in ("status", "folder", "later"):
            return dict(state="sources", sources=current)
        if choice == "reload":
            if not current["valid"] or not current["changed"]:
                return dict(state="sources", sources=current)
            snap = self.sources.load()
            details = dict(before=self.source_view, after=snap.summary())
            media = download_sources.check_medium(snap.media, self.kit) if snap.media else None

            def apply():
                snap.check()
                if snap.media:
                    require(download_sources.check_medium(snap.media, self.kit) == media, "sources_changed")
                    snap.check()
                return details["after"]
        else:
            require(choice in ("reset", "create", "local", "bundled", "default", "web",
                               "offline", "system_default", "system_offline"), "sources_action")
            if choice not in ("reset", "create"):
                self.source_snapshot()
            if choice == "local":
                require(self.kit, "missing_kit")
            media = local_port.choose_archive(compute=True) if choice == "local" else None
            self.guard(token)
            details, apply = self.sources.plan(choice, media=media, kit=self.kit)

        def accept():
            self.source_view = apply()
            self.host_revision = None
            self.diagnosis = None
            return dict(state="sources", sources=self.source_status(), accepted=True)

        return self.review(token, "sources", dict(details, choice=choice), accept)

    def preferences(self, token):
        saved = settings_transfer.SettingsTransfer(self.settings_root, guard=lambda: self.guard(token))
        return saved.handle({"op": "load"}).get("settings", {})

    def configure(self, token, target, record, grants, *, save=False):
        self.guard(token)
        if save:
            private_directory(self.state, create=True)
            data = dict(spec=target.spec, destination=target.destination, record=record)
            with personal_site.locked(self.state/"station.lock"):
                _save_station(self.state/"station.json", data)
        self.invalidate(token)
        epoch = self.epoch

        def verify(session, action, project):
            try:
                self.guard(session)
                permit = grants["submit" if action in ("admit", "retry") else "publish"]
                if not (permit and session == token and epoch == self.epoch and project["site"] == record["site"]):
                    return False
                current = target.verify(record)
                if action in ("admit", "retry"):
                    budget = project["plan"]["budget"]
                    local_provision.check_resources(current["limits"], dict(
                        cores=budget["v5"]["cores"], memory_bytes=budget["memory_bytes"],
                        orca_maxcore_mb=budget["v5"]["orca_maxcore_mb"], concurrent=budget["concurrent"]))
                    count = len(project["plan"]["source"]["candidates"]) if action == "admit" else 1
                    target.volumes({k:count*n for k,n in current["storage"].items()})
                self.guard(session)
                return epoch == self.epoch
            except Exception:
                return False

        target.mount(self.control, self.owner, token, record, grants, verify)
        self.target, self.record, self.destination = target, record, target.destination
        return dict(state="configured", site=record["site"], mode=record["mode"],
                    diagnosis=record["diagnosis"], grants=grants, mounted=True)

    def reopen(self, token, *, history=False):
        private_directory(self.state)
        data = _station(self.state/"station.json")
        require(self.kit, "missing_kit")
        previous = data.get("previous")
        if data["spec"]["pin"] != self.kit["pin"]:
            # A rollback across releases must be opened by the matching old desktop.
            require(previous and _same_pool(data, previous)
                    and previous["spec"]["pin"] == self.kit["pin"], "changed")
            data, previous = previous, None

        def port(row):
            return local_port.Target(self.kit, row["destination"], self.state, row["spec"]["mode"],
                                     row["spec"]["external_xtb"])

        target = port(data)
        if previous and previous["spec"]["pin"] == self.kit["pin"]:
            active = target.active_python()
            if active != data["record"]["python"]:
                require(_same_pool(data, previous) and previous["record"]["python"] == active, "site_changed")
                data = previous
                target = port(data)
        record = data["record"]
        if history:
            target.invoke("history", record=record)
            self.invalidate(token)
            target.mount(self.control, self.owner, token, record, OFF, lambda *_:False, history=True)
            return dict(state="history", mounted=True, grants=OFF)
        target.verify(record)
        return self.configure(token, target, record, OFF)

    def handle(self, token, request):
        self.guard(token)
        if request["action"] == "stop":
            return self.stop(token)
        if self.token != token:
            self.diagnosis = None
            self.epoch += 1
            self.token = token
            self.host_revision = None
            self.source_view = None
            self.destination = self.target = self.record = self.pending = None
        pending, self.pending = self.pending, None
        op = request["action"]
        if op in ("prepare", "plan", "reopen", "recover", "stage", "stop"):
            self.diagnosis = None
        if op == "confirm":
            require(pending and pending[0] == token and pending[1] == request.get("key")
                    and monotonic() < pending[2] and request.get("confirmed") is True, "expired")
            result = pending[3]()
            self.guard(token)
            return result
        if op == "sources":
            result = self.source_action(token, request["choice"])
            if request["choice"] == "status":
                result["suggested_channel"] = self.preferences(token).get("source", {}).get("channel")
            return result
        if op in ("inspect", "cancel"):
            return self.inspect()
        if op == "reopen":
            return self.reopen(token)
        if op == "recover":
            return self.reopen(token, history=True)
        if op == "history":
            from studio_projects import Projects
            self.invalidate(token)
            projects = Projects(private_directory(self.state), {})
            projects.history_only = True
            self.control.mount_local(self.owner, token, projects, {}, **OFF, verify=lambda *_:False)
            return dict(state="history", mounted=True, grants=OFF)
        if op == "prepare" and self.setup:
            name = request["distro"]
            snap = self.source_snapshot()
            facts = self.setup.inspect()
            # Do not silently replace a selection with a same-name registration
            # that appeared between inventory and opening the review dialog.
            require(self.host_revision and self.host_revision == facts.get("revision"), "changed")
            require(facts["state"] in ("select","confirm") and (
                (name == "new" and facts["can_install"]) or
                (name != "new" and any(x["name"] == name for x in facts["options"]))), "invalid_selection")

            def prepare():
                snap.check()
                self.host_revision = None
                result = self.setup.prepare(name, confirmed=True, expected=facts)
                self.destination = result.get("target")
                self.target = self.record = None
                self.invalidate(token)
                return result

            return self.review(token, op, dict(distro=name, phase=facts.get("pending"), sources=snap.summary(),
                                               step=facts.get("code"), reason=facts["reason"]), prepare)
        if op == "stage":
            need = requirements(request["mode"], request["xtb"], request.get("modules", {}))
            if need["mode"] == "model":
                return dict(state="model", **need, peak_extra_bytes=0,
                            reuse=["python", "rdkit", "playwright", "chromium"], missing=[])
            require(self.kit, "missing_kit")
            snap = self.source_snapshot()
            target = local_port.Target(self.kit, self.destination, self.state, need["mode"], request["xtb"])
            target.use_sources(snap)
            known = set(existing(self.state, target))
            selected = set(need["components"])
            need.update(reuse=sorted(selected & known), missing=sorted(selected - known),
                        source=snap.summary()["media"] or "compute.tar.gz", sources=snap.summary(),
                        cache_bytes=self.kit["bytes"] + (16 << 20))

            def stage():
                snap.check()
                plan = target.stage()
                self.guard(token)

                def install():
                    snap.check()
                    self.invalidate(token)
                    runtime = target.install(plan)
                    self.target, self.record = target, None
                    result = dict(state="unverified", components=runtime["components"], mode=runtime["mode"])
                    if plan.get("action") == "reactivate":
                        result["reactivated"] = "version-" + plan["resume_from"]
                    return result

                return self.review(token, "install", plan, install)

            return self.review(token, op, dict(target=self.destination or "Linux", **need,
                external_xtb=request["xtb"], pin=self.kit["pin"],
                archive="compute.tar.gz", bytes=self.kit["bytes"], expanded=self.kit["expanded"],
                sha256=self.kit["sha256"]), stage)
        target, record = self.target, self.record
        require(target is not None, "missing_kit")
        if op in ("reuse", "choose"):
            require(target.spec["mode"].endswith("refine"), "target")
            source = local_port.choose_archive() if op == "choose" else None
            plan = local_refine.plan_refine(source, target=target.destination)
            detail = plan.summary()
            detail["destination"] = target.destination or "Linux"
            if target.peer:
                from local_refine_archive import UNPACK_LIMIT
                costs = dict(work=UNPACK_LIMIT+detail["bytes"], scratch=1 << 30, output=1 << 30)
                detail["host_volumes"] = target.volumes(costs)

            def install_refine():
                if target.peer:
                    require(target.volumes(costs)["roles"] == detail["host_volumes"]["roles"], "changed")
                self.invalidate(token)
                receiver = (lambda: target.peer.open_refine(pin=target.spec["pin"])) if target.peer else None
                result = local_refine.apply_refine(plan, confirmed=True, licensed=True, open_receiver=receiver)
                return dict(state="unverified", communication=result["communication"])

            return self.review(token, "license", detail, install_refine)
        if op in ("rollback", "uninstall"):
            plan = target.invoke("maintain", operation=op)

            def maintain():
                self.invalidate(token)
                result = target.invoke("maintain", operation=op, confirmation=plan["confirmation"], confirmed=True)
                self.target = self.record = None
                if op == "rollback" and record is not None:
                    self.guard(token)
                    try:
                        _restore_station(self.state/"station.json", target, record, self.kit, plan, result)
                    except (KeyError, OSError, TypeError, ValueError, RuntimeError):
                        # The Linux switch is already committed. Preserve unrelated
                        # desktop state and ask for diagnosis instead of replaying it.
                        return dict(result, reason=HINT["site_changed"])
                return result

            return self.review(token, op, plan, maintain)
        if op == "plan":
            plan = target.invoke("plan")
            volumes = target.volumes(plan["storage"])
            details = dict(plan, host_volumes=volumes,
                           output=str(self.state/"reports") if target.peer else plan["site"]["work_root"])
            if plan.get("limits"):
                preferred = self.preferences(token).get("resources")
                if preferred:
                    details["preferred_budget"] = dict(
                        settings_transfer.review_budget(preferred, plan["limits"]), requested=preferred)
            if plan["probe"]["status"] == "blocked":
                return dict(state="blocked", code="site_changed", details=details, reason=HINT["site_changed"])
            if plan.get("limits"):
                self.diagnosis = (monotonic()+600, secrets.token_hex(16), dict(plan["limits"]))

            def configure():
                current = target.volumes(plan["storage"])
                require(current.get("roles") == volumes.get("roles"), "changed")
                result = target.invoke("apply", plan=plan, confirmed=True)
                return self.configure(token, target, result, OFF, save=True)

            return self.review(token, "configure", details, configure)
        require(record is not None, "site_changed")
        if op == "authorize":
            grants = {k:request[k] for k in OFF}
            require(all(type(v) is bool for v in grants.values()), "target")

            def authorize():
                if grants == OFF:
                    return self.stop(token)
                target.verify(record)
                return self.configure(token, target, record, grants)

            if grants != OFF:
                target.verify(record)
            return self.review(token, op, dict(site=record["site"], mode=record["mode"],
                               grants=grants, request=record["request"], storage=record["storage"]), authorize)
        plan = target.verify(record)
        if op == "ensemble":
            import quick_upgrade
            import verified_ensemble
            from portable_archive import MAX_ZIP_BYTES
            require(record["mode"].startswith("xyz-"), "target")
            path = local_port.choose_archive(ensemble=True)
            require(checked(path).st_size <= MAX_ZIP_BYTES, "archive_size")
            if path.name == "job.json":
                content, freeze = quick_upgrade.read(path)
                digest = content["sha256"]
            else:
                freeze = None
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                content = verified_ensemble.load(path, digest)
            ids = [item["id"] for item in json.loads(content["text"])["candidates"]]

            def register():
                if freeze:
                    dest = quick_upgrade.register(path, content, freeze, private_directory(self.state))
                else:
                    verified_ensemble.load(path, digest)
                    dest = path
                target.ensembles = {"gfn2-"+digest[:12]:dict(path=str(dest), sha256=digest)}
                return self.configure(token, target, record, OFF)

            details = dict(file=path.name, sha256=digest, candidates=ids)
            if freeze:
                details["freeze_id"] = freeze
            return self.review(token, op, details, register)
        if op == "water":
            require(record["mode"].endswith("refine"), "missing_orca")
            detail = dict(host=target.destination or "Linux", orca=plan["site"]["software"]["orca"],
                ranks=[1,2,4], scratch=plan["site"]["scratch_root"], **local_provision.WATER,
                timeout_seconds=120, energy_span_below_Eh=1e-7)
            return self.review(token, op, detail, lambda: target.invoke("water", record=record, confirmed=True))
        raise ValueError("target")


def bind(page, server, owner, identify, *, settings_root=None):
    assistant = Assistant(server.control, owner, identify)
    assistant.settings_root = settings_root
    url = server.url+"/wizard"

    def invoke(source, token, request):
        trusted = False
        try:
            require(source["page"] is page and source["frame"] is page.main_frame
                    and page.url == page.main_frame.url == url and type(request) is dict, "expired")
            assistant.guard(token)
            trusted = True
            result = assistant.handle(token, request)
        except Exception as exc:
            code = getattr(exc, "code", str(exc))
            if not isinstance(code, str) or not re.fullmatch("[a-z_]{2,64}", code):
                code = "check_failed"
            hints = {**REASONS, **local_refine_mpi.REASONS, **HINT}
            result = dict(state="blocked", code=code, reason=hints.get(code, "请检查目标、权限及离线包后复检，仍可建模和快筛。"))
            if trusted and code.startswith(("sources_", "media_")):
                result["sources"] = assistant.source_status()
        if trusted:
            result = dict(result, window_grants=server.control.local_grants(owner, token))
        return result

    page.expose_binding("localSetup", invoke)

    def current_limits():
        # Preview only. Reading preferences must never trigger a new host or WSL probe.
        diagnosis = assistant.diagnosis
        if (diagnosis and monotonic() < diagnosis[0] and not page.is_closed()
                and page.url == page.main_frame.url == url):
            try:
                assistant.guard(assistant.token)
            except Exception:
                return None
            return diagnosis[1], dict(diagnosis[2])

    return current_limits
