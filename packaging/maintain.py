"""User-level desktop transaction. Runs from a verified carrier, never from the target."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

SUPPORT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(SUPPORT))
import installer as base

WIN = os.name == "nt"
PYTHON = "runtime/python.exe" if WIN else "runtime/bin/python3.12"
LINK = "Auto-ConfoNMR.lnk" if WIN else "Auto-ConfoNMR.desktop"
KEEP = ["projects", "reports", "ledger", "licenses", "ORCA", "WSL", "system", "other versions"]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    info = base._check(path)
    with path.open("rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())), "changed")
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root, allowed=None):
    base._check(root, directory=True)
    result = {}
    folders = {parent for name in allowed or () for parent in Path(name).parents}
    for path in root.rglob("*"):
        if path.is_dir():
            base._check(path, directory=True)
            require(allowed is None or path.relative_to(root) in folders, "unowned")
            continue
        name = path.relative_to(root).as_posix()
        info = base._check(path)
        result[name] = dict(sha256=digest(path), bytes=info.st_size,
                            executable=not WIN and bool(info.st_mode & 0o100))
    return result


def read_image(image):
    files = inventory(image)
    if not WIN:
        pinned = json.loads(base._read(SUPPORT / "files.json", 8 << 20))
        require({k: v["sha256"] for k, v in files.items()} == pinned, "carrier")
    desktop = json.loads(base._read(image / "desktop.json", 1 << 20))
    notice = json.loads(base._read(image / "INTERNAL-TEST.json", 8192))
    require(notice["production_release"] is False and notice["pbs_sites"] == []
            and notice["desktop"] == files["desktop.json"]["sha256"]
            and desktop["application"] == base.DESKTOP_PIN
            and desktop["compute"]["sha256"] == files["compute.tar.gz"]["sha256"]
            and desktop["runtime_sha256"] == files["runtime.json"]["sha256"]
            and all(files["app/" + k]["sha256"] == v for k, v in desktop["members"].items())
            and PYTHON in files and "app/desktop_bootstrap.py" in files, "missing_kit")
    return files


def jobs():
    """Only consult an existing registered target for a destructive change."""
    import local_desktop
    import local_port
    import local_provision
    folder = Path.home() / "Auto-ConfoNMR-local"
    station = folder / "station.json"
    if not os.path.lexists(station):
        if WIN:
            return {"active": 0, "station": None}
        import ledger_store
        if Path.home() / ".local/state/Auto-ConfoNMR/ledger-v1" != ledger_store._directory():
            # Isolated desktop profiles cannot address another account's ledger.
            require(not os.path.lexists(Path.home() / ".local/state/Auto-ConfoNMR/ledger-v1"), "ledger")
            return {"active": 0, "station": None}
        return local_provision.pool_state()
    base._check(folder, directory=True)
    data = local_desktop._station(station)
    if WIN:
        spec = data["spec"]
        kit = local_port.package()
        require(spec["pin"] and spec["pin"] in (kit["pin"], kit.get("previous_pin")), "ledger")
        target = local_port.Target(dict(kit, pin=spec["pin"]), data["destination"], folder,
                                   spec["mode"], spec["external_xtb"])
        pool = target.invoke("maintain", operation="uninstall")["pool"]
    else:
        pool = local_provision.pool_state()
    require(pool["instance"] == data["record"]["ledger"], "ledger")
    return pool


def shortcut(image, folder):
    import desktop_bootstrap
    source = desktop_bootstrap.ROOT
    try:
        desktop_bootstrap.ROOT = image
        return desktop_bootstrap.shortcut(folder)
    finally:
        desktop_bootstrap.ROOT = source


def probe(image):
    subprocess.run([image / PYTHON, "-ISB", "-X", "utf8", image / "app/desktop_bootstrap.py", "--check"],
                   cwd=image, check=True, timeout=180, capture_output=True)


class Desktop:
    """Never adopt an unrecorded version or traverse user data during removal."""
    def __init__(self, source, files, root, home, inspect=jobs, check=probe, link=shortcut):
        self.source, self.files, self.root = source, files, root
        self.inspect, self.check, self.link = inspect, check, link
        self.key = base._digest(base._encode(files))
        self.image = root / ("v-" + self.key[:16])
        self.record = root / (self.image.name + ".json")
        self.active = root / "active.json"
        self.pending = root / "removal.json"
        self.shortcut = home / LINK

    def _state(self, scope):
        if not os.path.lexists(self.root):
            return None
        info = base._check(self.root, directory=True)
        require(WIN or (info.st_uid == os.getuid() and not info.st_mode & 0o077), "private")
        require(base._read(self.root / "owner.json", 8192) ==
                base._encode(dict(scope, directory=info.st_ino)), "owner")
        if not os.path.lexists(self.active):
            return None
        pointer = json.loads(base._read(self.active, 8192))
        require(set(pointer) == {"manifest", "link", "confirmation"}
                and all(re.fullmatch("[0-9a-f]{64}", v) for v in pointer.values()), "pointer")
        return pointer

    def _members(self):
        if os.path.lexists(self.record):
            require(base._read(self.record, 8192) == base._encode({"manifest": self.key}), "version")
        else:
            require(not os.path.lexists(self.image), "unowned")
        found = inventory(self.image, self.files) if os.path.lexists(self.image) else {}
        require(found.keys() <= self.files.keys(), "unowned")
        return found

    def _idle(self):
        pool = self.inspect()
        require(type(pool) is dict and type(pool.get("active")) is int and pool["active"] == 0,
                "active_work")
        # Snapshot by value. A mutable response or False in place of integer
        # zero must not silently extend an earlier authorization.
        return json.loads(base._encode(pool))

    def preview(self, remove=False):
        scope = base._identity(self.root)
        current = self._state(scope)
        linked = digest(self.shortcut) if os.path.lexists(self.shortcut) else None
        if os.path.lexists(self.pending):
            plan = json.loads(base._read(self.pending, 65536))
            body = {k: v for k, v in plan.items() if k != "confirmation"}
            require("removal_id" not in body and plan["confirmation"] == base._digest(base._encode(body))
                    and plan["scope"] == scope and plan["action"] == "uninstall"
                    and plan["manifest"] == self.key and current in (None, plan["previous"])
                    and linked in (None, plan["link"]), "resume with original carrier")
            pool = self._idle()
            require(all(base._encode(pool.get(k)) == base._encode(plan["pool"].get(k))
                        for k in ("instance", "state")), "active_work")
            if base._encode(pool) != base._encode(plan["pool"]):
                # Reconfirm the current observation, but do not lose the name
                # of an already detached image or rewrite its original receipt.
                body.update(pool=pool, removal_id=plan["confirmation"])
                return dict(body, confirmation=base._digest(base._encode(body)))
            return plan
        require(not linked or (current and current["link"] == linked), "shortcut")
        same = current and current["manifest"] == self.key
        found = self._members()
        changes = [n for n in self.files if found.get(n) != self.files[n]]
        if remove:
            require(same and not changes, "repair")
            action = "uninstall"
        elif same:
            action = "repair" if changes or not linked else "reuse"
        else:
            action = "update" if current else "install"
        pool = self._idle() if current and action != "reuse" else None
        size = sum(self.files[k]["bytes"] for k in changes)
        plan = dict(schema=1, scope=scope, previous=current, link=linked, pool=pool,
                    manifest=self.key, target="windows-desktop" if WIN else "ubuntu-desktop",
                    files=len(self.files), changed=len(changes), source="offline", download_bytes=0,
                    observed=base._digest(base._encode(found)), action=action, keep=KEEP,
                    peak_extra_bytes=0 if remove or action == "reuse" else size + (64 << 20),
                    steps=["unlink", "remove"] if remove else [] if action == "reuse"
                    else ["stage", "verify", "activate"], compute_authority=False, production_release=False)
        return dict(plan, confirmation=base._digest(base._encode(plan)))

    def _copy(self, name, spec):
        dest = self.image / name
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(dest.parent.resolve() == dest.parent, "redirect")
        with tempfile.NamedTemporaryFile(dir=self.root, prefix=".member-", delete=False) as out:
            with (self.source / name).open("rb") as src:
                shutil.copyfileobj(src, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        part = Path(out.name)
        require(digest(part) == spec["sha256"], "carrier")
        if not WIN:
            part.chmod(0o700 if spec["executable"] else 0o600)
        if os.path.lexists(dest):
            base._check(dest)
        os.replace(part, dest)

    def _unchanged(self, plan):
        require(base._identity(self.root) == plan["scope"] and
                self._state(plan["scope"]) == plan["previous"], "changed")
        if plan["pool"] is not None:
            require(base._encode(self._idle()) == base._encode(plan["pool"]), "active_work")
        link = digest(self.shortcut) if os.path.lexists(self.shortcut) else None
        require(link == plan["link"], "shortcut")

    def _remove(self, plan):
        trash = self.root / ("removed-" + plan.get("removal_id", plan["confirmation"]))
        if os.path.lexists(trash):
            require(os.path.lexists(self.pending) and not os.path.lexists(self.image)
                    and not os.path.lexists(self.active), "unowned")
        if not os.path.lexists(self.pending):
            self._unchanged(plan)
            base._atomic(self.pending, base._encode(plan))
        require(self.preview(True) == plan, "review")
        if os.path.lexists(self.shortcut):
            self.shortcut.unlink()
        if os.path.lexists(self.active):
            self.active.unlink()
            base._flush(self.root)
        if os.path.lexists(self.image):
            require(self._members() == self.files, "changed")
            base._publish_new(self.image, trash)
        if os.path.lexists(trash):
            remaining = inventory(trash, self.files)
            require(all(self.files.get(n) == v for n, v in remaining.items()), "changed")
            for name in remaining:
                (trash / name).unlink()
            for folder in sorted(trash.rglob("*"), reverse=True):
                folder.rmdir()
            trash.rmdir()
        self.pending.unlink()
        base._flush(self.root)

    def apply(self, confirmation, remove=False):
        plan = self.preview(remove)
        require(confirmation == plan["confirmation"] and remove == (plan["action"] == "uninstall"), "review")
        if plan["action"] == "reuse":
            return self.image
        require(shutil.disk_usage(self.root.parent).free >= plan["peak_extra_bytes"], "low_space")
        if not os.path.lexists(self.root):
            stage = Path(tempfile.mkdtemp(dir=self.root.parent, prefix=".setup-"))
            base._atomic(stage / "owner.json", base._encode(dict(plan["scope"], directory=stage.stat().st_ino)))
            base._publish_new(stage, self.root)
        with base._lock(self.root):
            if os.path.lexists(self.pending):
                require(remove, "review")
                return self._remove(plan)
            self._unchanged(plan)
            found = self._members()
            require(base._digest(base._encode(found)) == plan["observed"], "review")
            receipt = self.root / ("confirmed-" + confirmation + ".json")
            if os.path.lexists(receipt):
                require(base._read(receipt, 65536) == base._encode(plan), "receipt")
            else:
                base._atomic(receipt, base._encode(plan))
            if remove:
                return self._remove(plan)
            if not self.record.exists():
                base._atomic(self.record, base._encode({"manifest": self.key}))
            base._directory(self.image)
            for name, spec in self.files.items():
                if found.get(name) != spec:
                    self._copy(name, spec)
            require(self._members() == self.files, "carrier")
            self.check(self.image)
            with tempfile.TemporaryDirectory(dir=self.shortcut.parent) as temp:
                link = self.link(self.image, Path(temp))
                pointer = dict(manifest=self.key, link=digest(link), confirmation=confirmation)
                self._unchanged(plan)
                # An absent shortcut is repairable on reopen, even after a crash.
                if plan["link"]:
                    self.shortcut.unlink()
                base._atomic(self.active, base._encode(pointer))
                base._publish_new(link, self.shortcut)
            return self.image


def ask(title, body, buttons=1):
    title = "Auto-ConfoNMR | " + title
    if WIN:
        return ctypes.windll.user32.MessageBoxW(None, body, title, buttons | 0x10000)
    gtk = ctypes.CDLL("libgtk-3.so.0")
    if not gtk.gtk_init_check(None, None):
        raise RuntimeError("Display required")
    gtk.gtk_message_dialog_new.restype = ctypes.c_void_p
    dialog = ctypes.c_void_p(gtk.gtk_message_dialog_new(
        None, 0, 0, {0: 1, 1: 5, 3: 4, 4: 4}[buttons], b"%s", body.encode()))
    gtk.gtk_window_set_title(dialog, title.encode())
    result = gtk.gtk_dialog_run(dialog)
    gtk.gtk_widget_destroy(dialog)
    while gtk.gtk_events_pending():
        gtk.gtk_main_iteration()
    return {-5: 1, -8: 6, -9: 7}.get(result, 2)


def main(image):
    os.umask(0o077)
    files = read_image(image)
    sys.path.insert(0, str(image / "app"))
    import desktop_bootstrap
    desktop_bootstrap.prepare()
    home = Path.home().resolve(strict=True)
    root = (Path(os.environ["LOCALAPPDATA"]) if WIN else home) / "Auto-ConfoNMR-app"
    client = Desktop(image, files, root, home)
    plan = client.preview()
    if plan["action"] in ("reuse", "uninstall"):
        choice = 7 if plan["action"] == "uninstall" else ask(
            "Setup", "打开工作台？选择“否”预览卸载。\nOpen Studio? Choose No to review removal.", 3)
        if choice == 7:
            plan = client.preview(remove=True)
            if ask("Remove", f"移除当前应用和快捷方式？\nRemove {plan['files']} files in {client.image}"
                   f"\n{client.shortcut}\n保留旧版本、项目、报告、台账、许可、ORCA、WSL 和系统依赖。"
                   "\nKeep other versions, user data, jobs, licenses and system components.") == 1:
                client.apply(plan["confirmation"], remove=True)
            return
        if choice != 6:
            return
    else:
        label = {"install": "安装", "repair": "修复", "update": "切换版本"}[plan["action"]]
        if ask("Setup", f"{label} / {plan['action']} · INTERNAL-TEST\n{client.image}\n{client.shortcut}\n"
               f"{plan['changed']} files · {plan['peak_extra_bytes'] >> 20} MiB · 0 downloaded\n"
               "仅建模。确认后校验文件并创建快捷方式。请查看 LICENSE 与 LICENSE_NOTICE.md。\n"
               "Modelling only. Verify files and create shortcut. No jobs or permissions.") != 1:
            return
        client.apply(plan["confirmation"])
        pbs = client.image / ("Auto-ConfoNMR-PBS.cmd" if WIN else "Auto-ConfoNMR-PBS")
        if ask("Ready", "安装完成。现在打开普通工作台？\nOpen regular Studio now?\n\n"
               f"已登记的 PBS 请单独打开 / Registered PBS launcher:\n{pbs}", 4) != 6:
            return
    dest = client.image
    subprocess.Popen([dest / PYTHON, "-ISB", "-X", "utf8", dest / "app/desktop_bootstrap.py"],
                     cwd=dest, creationflags=subprocess.CREATE_NO_WINDOW if WIN else 0,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve(strict=True))
    except Exception as exc:
        reason = str(exc)
        hint = {"active_work": "请先核实原作业。Check outstanding jobs.",
                "low_space": "请释放磁盘空间。Free disk space.",
                "shortcut": "已有其他同名快捷方式。Keep the existing shortcut and check its owner."}
        ask("Repair", hint.get(reason, "请核实原台账和安装目录，从已验证的完整包重新预览。"
                "\nCheck the original ledger, libraries and target. Reopen the verified carrier.")
            + "\n" + type(exc).__name__, 0)
        raise
