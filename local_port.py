"""Desktop ports for a fixed kit, native file selection and verified target calls."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import component_cache
import download_sources
import local_compute
import local_provision
from local_windows_channel import WindowsTarget
from local_windows_native import private_directory, require
import personal_site


def choose_archive(*, ensemble=False, compute=False, registration=False):
    """OS dialog only. File names never pass through a URL, JavaScript or a shell."""
    require(sum((ensemble, compute, registration)) <= 1, "dialog")
    caption = "Auto-ConfoNMR PBS · 选择本人登记 / Select private registration (.json)"
    if os.name == "nt":
        from ctypes import wintypes as w
        class Dialog(ctypes.Structure):
            _fields_ = [(k, getattr(w, kind)) for k, kind in (
                ("size","DWORD"), ("owner","HWND"), ("instance","HINSTANCE"), ("filter","LPCWSTR"),
                ("custom","LPWSTR"), ("capacity","DWORD"), ("index","DWORD"), ("file","LPWSTR"),
                ("max","DWORD"), ("title","LPWSTR"), ("max_title","DWORD"), ("dir","LPCWSTR"),
                ("caption","LPCWSTR"), ("flags","DWORD"))] + [("reserved", ctypes.c_byte*64)]
        buf = ctypes.create_unicode_buffer(32768)
        dlg = Dialog(size=152 if ctypes.sizeof(ctypes.c_void_p) == 8 else 88,
                     caption=caption if registration else None,
                     filter=("PBS registration\0*.json\0\0" if registration else
                             "GFN2 XYZ\0*.json\0\0" if ensemble else
                             "Compute kit\0*.tar.gz\0\0" if compute else "ORCA Linux\0*.tar.xz\0\0"),
                     index=1,
                     file=ctypes.cast(buf, w.LPWSTR), max=len(buf),
                     flags=0x180C | (0x02000000 if registration else 0))  # OFN_DONTADDTORECENT
        native = ctypes.WinDLL("comdlg32")
        if native.GetOpenFileNameW(ctypes.byref(dlg)):
            return Path(buf.value)
        if registration and native.CommDlgExtendedError():
            raise OSError("PBS file dialog unavailable")
    else:
        gtk = ctypes.CDLL("libgtk-3.so.0")
        if not gtk.gtk_init_check(None, None):
            raise ValueError("dialog")
        gtk.gtk_file_chooser_dialog_new.restype = ctypes.c_void_p
        dialog = ctypes.c_void_p(gtk.gtk_file_chooser_dialog_new(
            caption.encode() if registration else
            b"GFN2 XYZ (.json)" if ensemble else b"Compute kit (.tar.gz)" if compute else b"ORCA Linux (.tar.xz)",
            None, 0, b"Cancel", -6, b"Open", -3, None))
        try:
            if gtk.gtk_dialog_run(dialog) == -3:
                gtk.gtk_file_chooser_get_filename.restype = ctypes.c_char_p
                return Path(os.fsdecode(gtk.gtk_file_chooser_get_filename(dialog)))
        finally:
            gtk.gtk_widget_destroy(dialog)
            while gtk.gtk_events_pending():
                gtk.gtk_main_iteration()
    if registration:
        return None
    raise ValueError("cancelled")


def registration_error():
    """A graphical launcher may not have a visible console. Never include a file path."""
    body = ("无法打开 PBS 工作台。请核对本人登记文件与桌面环境。\n"
            "Cannot open the PBS workbench. Check your private registration and desktop setup.")
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, body, "Auto-ConfoNMR PBS", 0x10)
        return
    gtk = ctypes.CDLL("libgtk-3.so.0")
    if gtk.gtk_init_check(None, None):
        gtk.gtk_message_dialog_new.restype = ctypes.c_void_p
        dialog = ctypes.c_void_p(gtk.gtk_message_dialog_new(None, 0, 3, 1, b"%s", body.encode()))
        try:
            gtk.gtk_dialog_run(dialog)
        finally:
            gtk.gtk_widget_destroy(dialog)


def package():
    root = Path(__file__).resolve().parents[1]
    if not (root/"desktop.json").exists():
        return None
    desktop = json.loads((root/"desktop.json").read_bytes())
    kit = desktop.get("compute")
    if not kit:
        return None
    require(all(re.fullmatch(r"[0-9a-f]{64}", kit[k]) for k in ("pin", "sha256"))
            and 0 < kit["expanded"] <= 2 << 30 and 0 < kit["bytes"] <= 1 << 30, "archive_size")
    return dict(kit, archive=root/"compute.tar.gz", version=desktop["version"])


class Target:
    def __init__(self, kit, destination, state, mode, external_xtb):
        require(kit and mode in local_provision.MODES, "missing_kit")
        local_compute.components(mode, external_xtb)
        require(bool(destination) == (os.name == "nt"), "target")
        self.peer = WindowsTarget(destination) if destination else None
        self.state, self.destination, self.kit = state, destination, kit
        self.spec = dict(mode=mode, external_xtb=external_xtb, pin=kit["pin"])
        if not self.peer:
            self.base = local_provision.linux_home()/".local/share/Auto-ConfoNMR"
        self.cache = None
        self._authority = None
        self._selection = None
        self._medium = None
        self.ensembles = {}

    def volumes(self, storage):
        if self.peer:
            return self.peer.volumes(self.state, storage)
        return {}

    def active_python(self):
        """Select a saved record only. Verification still precedes every mount."""
        if self.peer:
            return self.peer.active_python(self.spec["pin"])
        compute = local_compute.Compute(self.base/"compute", None, **self.spec)
        _, active = compute._state()
        require(active and active["pin"] == self.spec["pin"], "site_changed")
        return str(compute.root/active["version"]/local_compute.PYTHON)

    def use_sources(self, snapshot):
        """Only the byte location can vary. The original desktop owns every pin."""
        snapshot.check()
        self._authority = None
        self._medium = (download_sources.check_medium(snapshot.media, self.kit)
                        if snapshot.media else None)
        self._selection = snapshot

    def _source(self):
        # Bundled and external copies of the same reviewed kit use one cache.
        if self._selection:
            self._selection.check()
            if self._selection.media:
                require(download_sources.medium_identity(self._selection.media) == self._medium,
                        "sources_changed")
        return "bundled", None

    def _review(self):
        origin, source = self._source()
        target = "wsl-compute" if self.peer else "ubuntu-compute"
        return component_cache.compute_authority(target, self.kit, source=source, origin=origin)

    def _authorize(self):
        require(self._authority == self._review(), "changed")

    def _archive(self):
        origin, source = self._source()
        target = "wsl-compute" if self.peer else "ubuntu-compute"
        kit = self.kit
        if self._selection and self._selection.media:
            kit = dict(kit, archive=self._selection.media)
        return component_cache.compute_archive(self.state, target, kit, source=source, origin=origin)

    def stage(self):
        self._authority = None
        authority = self._review()
        plan = self._stage()
        require(authority == self._review(), "changed")
        self._authority = authority
        return plan

    def _stage(self):
        kit = self.kit
        private_directory(self.state, create=True)
        if self.peer:
            archive = self._archive()
            result = self.peer.bootstrap(archive, sha256=kit["sha256"], **self.spec)
            self.volumes(dict(work=kit["expanded"]+kit["bytes"]+result["peak_extra_bytes"],
                              output=1 << 30, scratch=4 << 30))
            return result
        local_provision.private(self.base, create=True)
        folder = self.base/("cache-"+kit["pin"])
        compute = local_compute.Compute(self.base/"compute", None, **self.spec)
        self.cache = None
        for candidate in (folder, *sorted(self.base.glob(folder.name+"-repair-*"))):
            if not os.path.lexists(candidate):
                continue
            try:
                local_provision.private(candidate)
                _, files = local_compute._profile(candidate, kit["pin"], compute.selected)
                for name, spec in files.items():
                    for part in Path(name).parents:
                        local_compute._private(candidate/part, True)
                    local_compute._member(candidate/name, spec)
                self.cache = candidate
                break
            except (OSError, RuntimeError, ValueError):
                continue
        if self.cache is None:
            archive = self._archive()
            require(shutil.disk_usage(self.base).free >= kit["expanded"]+128*1024**2, "low_space")
            with tempfile.TemporaryDirectory(dir=self.base) as tmp:
                stage = local_compute.extract_archive(archive, Path(tmp)/"bundle", kit["sha256"])
                if os.path.lexists(folder):
                    folder = self.base/(folder.name+"-repair-"+Path(tmp).name)
                local_compute._publish(stage, folder)
                self.cache = folder
        plan = local_compute.Compute(self.base/"compute", self.cache, **self.spec).preview()
        require(shutil.disk_usage(self.base).free >= plan["peak_extra_bytes"], "low_space")
        return plan

    def install(self, plan):
        self._authorize()
        if self.peer:
            cost = self.kit["expanded"] + self.kit["bytes"] + plan["peak_extra_bytes"]
            self.volumes(dict(work=cost, output=1 << 30, scratch=4 << 30))
            archive = self._archive()
            self._authorize()
            return self.peer.bootstrap(archive, sha256=self.kit["sha256"], **self.spec,
                                       action="apply", confirmation=plan["confirmation"])
        compute = local_compute.Compute(self.base/"compute", self.cache, **self.spec)
        return compute.apply(plan["confirmation"], confirmed=True, authorize=self._authorize)

    def invoke(self, action, **kwargs):
        data = dict(self.spec, **kwargs)
        if action == "maintain":
            data["previous_pin"] = self.kit.get("previous_pin")
        if self.peer:
            from local_windows_native import windows_limits
            if action not in ("history","maintain"):
                data["host_limits"] = windows_limits()
            result = self.peer.invoke(action, data, pin=self.spec["pin"])
        else:
            compute = local_compute.Compute(self.base/"compute", None, **self.spec)
            runtime = compute.inspect()
            env = dict(HOME=str(local_provision.linux_home()), PATH="/usr/bin:/bin",
                       LC_ALL="C.UTF-8", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
            script = Path(runtime["root"])/"app/local_target.py"
            proc = subprocess.run([runtime["python"], "-IB", "-X", "utf8", script],
                input=json.dumps(dict(action=action, payload=data), allow_nan=False).encode(),
                capture_output=True, timeout=900, env=env, cwd="/")
            require(not proc.returncode and len(proc.stdout) <= 131072, "target_failed")
            result = json.loads(proc.stdout, object_pairs_hook=personal_site._unique_fields)
        if "blocked" in result:
            raise ValueError(result["blocked"])
        return result

    def verify(self, record):
        result = self.invoke("verify", record=record)
        self.volumes(result["storage"])
        return result

    def worker(self):
        runtime = local_compute.Compute(self.base/"compute", None, **self.spec).inspect()
        # Keep the registry and template paths used by the native snapshot.
        # Only the isolated compute interpreter contains the worker dependencies.
        return runtime["python"], str(Path(__file__).resolve().with_name("managed_host.py"))

    def mount(self, control, owner, token, record, grants, verify, *, history=False):
        import studio_setup
        key = record["site"]
        spec = dict(limits=record["limits"], request=record["request"], ensembles=self.ensembles)
        storage = record["storage"]
        state = private_directory(self.state, create=True)
        output = private_directory(state/"reports", create=True)
        if self.peer:
            target = {k:self.destination[k] for k in ("distro", "user", "uid")}
            target.update({k:record[k] for k in ("python", "entry", "site")})
            spec["wsl"] = dict(target=target, storage=storage, output=str(output))
        # Use exactly the same profile, snapshot and execution adapters as manual registration.
        with tempfile.TemporaryDirectory(dir=state) as tmp:
            config, policy = Path(tmp)/"sites", Path(tmp)/"policy"
            personal_site.write_record(config, {key:spec})
            personal_site.write_record(policy, {key:dict(output_bytes=storage["output"],
                                                         scratch_bytes=storage["scratch"])})
            projects = studio_setup.profiles(state, config)
            if self.peer:
                channel = projects.sites[key].channel
                channel.check_registration = self.peer._prefix
            engines = studio_setup.engines(projects, policy, trusted_worker=None if self.peer else self.worker)
            projects.history_only = history
        control.mount_local(owner, token, projects, engines, submit=grants["submit"],
                            publish=grants["publish"], verify=verify)
