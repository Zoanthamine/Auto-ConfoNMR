"""B07. The trusted desktop alone selects an existing instance or confirms one system step."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

import local_windows_native as native
from local_windows_native import Blocked, checked, private_directory, require

CLOUD = b"""#cloud-config
users:
  - name: confonmr
    lock_passwd: true
    shell: /bin/bash
write_files:
  - path: /etc/wsl.conf
    append: true
    content: |

      [user]
      default=confonmr
"""
REASONS = {
    "windows_required": "本步骤仅用于 Windows 本机计算。",
    "windows11_x64": "需要 Windows 11 x64 和 64 位桌面程序。",
    "policy": "组织策略禁止运行 WSL，请联系管理员。",
    "access_denied": "系统拒绝读取或运行 WSL，请核对账号权限和组织策略。",
    "features_unavailable": "无法读取系统组件和虚拟化状态，请核对系统权限。",
    "launcher_missing": "找不到系统 WSL 启动入口，请核对 Windows 组件。",
    "virtualization": "未检测到虚拟化支持，请核对固件设置。",
    "select": "请选择已有的 Ubuntu WSL2，或另装独立的 Ubuntu 26.04。",
    "empty": "WSL 已安装，尚无发行版。可另装独立的 Ubuntu 26.04。",
    "system": "需要系统授权以启用 WSL，可能需要重启。完成后重新打开向导。",
    "restart": "请自行决定何时重启 Windows。重启后重新打开向导复查。",
    "system_unknown": "系统安装结果仍不确定，请先核实 Windows 组件。不会重复安装。",
    "certificate": "系统报告证书错误。请管理员核对证书、代理和系统时间，再检查原安装状态。请勿重复安装。",
    "network": "系统未能解析或连接下载主机。请核对网络并先检查原安装状态。请勿重复安装。",
    "system_offline": "请由管理员按系统离线流程启用 WSL，完成后重新检查本机。应用不会运行外部系统安装包。",
    "distro_offline": "请按系统离线指引安装并完成 Ubuntu 首次设置，再检查本机并选择已有的 WSL2 实例。",
    "web_unavailable": "无法确认此版 WSL 支持通过官方网络渠道安装发行版。请改选默认渠道、离线指引或已有实例。",
    "elevation_declined": "系统授权已取消，可稍后重新确认。",
    "elevation_failed": "系统授权失败，请核对管理员权限。",
    "wsl_unavailable": "已发现 WSL 注册信息，但无法确认服务状态，请检查 Windows 组件。",
    "vmp_unavailable": "虚拟机平台组件不可用。请检查 Windows 组件与重启状态，保留已有发行版。",
    "registration_pending": "WSL 注册信息尚不一致，请等待系统完成后复查。",
    "register": "将注册独立 Ubuntu 26.04，并使用专属首次配置创建普通用户。",
    "register_unknown": "新发行版注册结果待核实，已暂停重复注册。请检查本机并明确选择要复核的已有实例。",
    "initialize": "请确认启动新发行版，等待首次配置完成后核实普通用户。",
    "initialization": "账户尚未就绪，请在 Ubuntu 系统窗口完成首次配置后复查或改选。",
    "cloud_failed": "首次配置尚未成功，请保留该实例并检查系统初始化结果。",
    "cloud_conflict": "首次配置文件已存在或已改变。已保留原文件，请改选目标。",
    "windows_space": "Windows 个人目录所在卷可用空间不足，暂缓新装。",
    "unsupported_launcher": "此版 WSL 不支持独立命名与延后启动，请改选现有实例。",
    "invalid_selection": "请选择列表中的受支持发行版。",
    "unsupported": "仅支持 Ubuntu 22.04、24.04 或 26.04 x86-64 的 WSL2。可改选或并存新装。",
    "unsafe_home": "请改用本人拥有、不可由他人修改且位于发行版根文件系统的主目录。",
    "changed": "本机状态或目标已改变，请重新点击“检查本机”并核对目标。",
    "unsafe_acl": "目录权限不符合个人使用要求，请选择新的私有目录。",
    "unsafe_path": "目录或记录存在链接或异常文件，请改用安全位置。",
    "invalid_journal": "恢复记录不完整，请核对原实例。不会重复安装。",
    "busy": "另一安装窗口正在处理此目标，请稍后复查。",
    "distribution_stopped": "所选 Ubuntu 已停止。请重新选择并确认启动后再复检。",
    "archive_changed": "离线计算包摘要已改变，请重新选择经过核实的安装包。",
    "invalid_active": "当前计算版本和已核准的安装包不一致，请重新检查本机安装。",
    "incomplete_install": "计算端入口或依赖不完整，请重新检查本机安装。",
    "unsafe_tree": "计算目录内容或权限已改变，请重新检查安装。",
    "invalid_reply": "系统返回的数据无法验证，请复查目标。",
    "host_memory_unknown": "Windows 可用物理内存无法确认，请重新检测。",
    "host_cpu_unknown": "Windows 进程的处理器使用范围无法确认，请重新检测。",
    "timeout": "系统响应超时，请先复查当前状态。",
    "cancelled": "尚未确认，本次未做变更。",
    "ready": "已核实 Ubuntu 和普通用户。仍需检查计算环境和工具。",
}


def _reply(code, *, state="blocked", **values):
    return dict(state=state, code=code, reason=REASONS.get(code, "无法核实系统状态，请稍后复查。"),
                can_model=True, can_install=False, options=[], pending=None) | values


def _install_issue(exit_code, fallback):
    """Recognize only explicit WinHTTP errors or the corresponding HRESULT_FROM_WIN32.

    https://learn.microsoft.com/windows/win32/winhttp/error-messages
    The diagnostic does not prove whether a system change was committed.
    """
    if type(exit_code) is not int or not -(1 << 31) <= exit_code < (1 << 32):
        return fallback
    code = exit_code & 0xffffffff
    if code >> 16 == 0x8007:
        code &= 0xffff
    if code in (12037, 12038, 12045, 12057, 12169, 12170, 12175, 12179):
        return "certificate"
    if code in (12007, 12029):
        return "network"
    if code == 12002:
        return "timeout"
    return fallback


def _supported(row):
    return row["version"] == 2 and row["flavor"].lower() in ("", "ubuntu")


def _find(rows, name, registration=None):
    require(isinstance(name, str) and native.NAME.fullmatch(name), "invalid_selection")
    row = next((row for row in rows if row["name"] == name), None)
    require(row and (registration is None or row["registration"] == registration), "changed")
    require(_supported(row), "unsupported")
    return row


def _read_guest(prefix, *argv, code="initialization", timeout=30):
    result = native.run(*prefix, *argv, timeout=timeout)
    require(result.returncode == 0 and len(result.stdout) <= 8192, code)
    return result.stdout.decode("utf-8").rstrip("\r\n")


def probe(row, *, first=False, user=None):
    """Use fixed Linux utilities, independent of Python or a login shell."""
    name = row["name"]
    prefix = ["--distribution", name, "--cd", "/"]
    if user is not None:
        require(native.USER.fullmatch(user) and user != "root", "changed")
        prefix.extend(["--user", user])
    prefix.append("--exec")
    # The selected name can be re-registered while another setup window is open.
    # Recheck before waking a guest as well as after first-boot initialization.
    _find(native.inventory(), name, row["registration"])
    if first:
        status = _read_guest(prefix, "/usr/bin/cloud-init", "status", "--wait",
                             timeout=600, code="cloud_failed")
        require("status: done" in status.splitlines(), "cloud_failed")
        # The instance may not have reloaded its new default user yet.
        prefix = ["--distribution", name, "--user", "confonmr", "--cd", "/", "--exec"]
    username = _read_guest(prefix, "/usr/bin/id", "-un")
    uid = int(_read_guest(prefix, "/usr/bin/id", "-u"))
    require(native.USER.fullmatch(username) and username != "root"
            and 1000 <= uid < 2**32 - 1, "initialization")
    if first:
        require(username == "confonmr", "cloud_failed")
        groups = _read_guest(prefix, "/usr/bin/id", "-Gn").split()
        require(not {"root", "sudo", "admin", "wheel"}.intersection(groups), "cloud_failed")
    kernel = _read_guest(prefix, "/usr/bin/uname", "-rm")
    require("wsl2" in kernel.lower() and kernel.endswith(" x86_64"), "unsupported")
    lines = _read_guest(prefix, "/usr/bin/head", "-c", "4096", "/etc/os-release").splitlines()
    release = dict(line.split("=", 1) for line in lines if "=" in line)
    version = release.get("VERSION_ID", "").strip('"')
    require(release.get("ID", "").strip('"') == "ubuntu"
            and version in (("26.04",) if first else ("22.04", "24.04", "26.04")), "unsupported")
    home = _read_guest(prefix, "/usr/bin/printenv", "HOME")
    require(home == f"/home/{username}" and _read_guest(
        prefix, "/usr/bin/realpath", "-e", home) == home, "unsafe_home")
    root_dev, info = _read_guest(prefix, "/usr/bin/stat", "-c", "%d:%u:%a", "/", home).splitlines()
    device, owner, mode = info.split(":")
    require(root_dev.split(":")[0] == device and int(owner) == uid and not int(mode, 8) & 0o022
            and _read_guest(prefix, "/usr/bin/stat", "-f", "-c", "%T", home)
            in ("ext2/ext3", "ext4"), "unsafe_home")
    _read_guest(prefix, "/usr/bin/test", "-w", home, code="unsafe_home")
    _find(native.inventory(), name, row["registration"])
    return dict(distro=name, user=username, uid=uid, home=home, release=version,
                registration=row["registration"])


@contextmanager
def _exclusive(directory):
    path = directory / "wsl.lock"
    if os.path.lexists(path):
        checked(path)
    with path.open("a+b") as lock:
        require(os.path.samestat(checked(path), os.fstat(lock.fileno())), "unsafe_path")
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Blocked("busy") from exc
        yield


def _cloud_identity(info):
    # The common template alone cannot distinguish an unrelated user-data file.
    require(info.st_ino != 0, "cloud_conflict")
    key = (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0))
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def _read(path, limit, *, cloud_id=None):
    info = checked(path)
    require(info.st_size <= limit, "unsafe_path")
    with path.open("rb") as source:
        opened = os.fstat(source.fileno())
        require(os.path.samestat(info, opened), "unsafe_path")
        if cloud_id is not None:
            require(_cloud_identity(opened) == cloud_id, "cloud_conflict")
        return source.read(limit + 1)


def _verify_cloud(path, item):
    try:
        checked(path.parent, folder=True)
        require(_read(path, 4096, cloud_id=item.get("cloud_id")) == CLOUD, "cloud_conflict")
    except FileNotFoundError as exc:
        raise Blocked("cloud_conflict") from exc


def _guard(call):
    try:
        return call()
    except Blocked as exc:
        return _reply(str(exc))
    except PermissionError:
        return _reply("access_denied")
    except subprocess.TimeoutExpired:
        return _reply("timeout")
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        return _reply("unavailable")


class WindowsSetup:
    """One private record per desktop installation. Resume never installs, boots or edits."""

    def __init__(self, state_dir, *, sources=None):
        self.directory = Path(state_dir)
        self.record = self.directory / "wsl-v1.json"
        self.sources = sources

    def _load(self, account):
        if not os.path.lexists(self.directory):
            return None
        private_directory(self.directory)
        if not os.path.lexists(self.record):
            return None
        try:
            raw = _read(self.record, 4096)
            item = json.loads(raw)
            fields = {"name", "account", "boot", "phase", "registration"}
            if "cloud_id" in item:
                fields.add("cloud_id")
                require(item["phase"] in ("register", "registering", "initialize")
                        and native.DIGEST.fullmatch(item["cloud_id"]), "invalid_journal")
            require(item.keys() == fields
                    and raw == json.dumps(item, sort_keys=True).encode()
                    and native.NEW.fullmatch(item["name"])
                    and item["boot"].isdigit()
                    and item["phase"] in ("system", "restart", "register", "registering",
                                          "initialize", "complete")
                    and (native.DIGEST.fullmatch(item["registration"])
                         if item["phase"] in ("initialize", "complete")
                         else item["registration"] == ""), "invalid_journal")
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise Blocked("invalid_journal") from exc
        require(item["account"] == account, "changed")
        return item

    def _save(self, item, phase, **updates):
        item.update(phase=phase, **updates)
        with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as target:
            target.write(json.dumps(item, sort_keys=True).encode())
            target.flush()
            os.fsync(target.fileno())
        os.replace(target.name, self.record)

    def _view(self, facts, item, source=None):
        rows = facts["options"]
        # Exclude volatile free space from approval identity. Capacity is remeasured on use.
        basis = [facts[k] for k in ("account", "boot", "wsl", "custom", "vmp")]
        basis.extend([source.revision if source else None, facts.get("web_download", False)])
        basis.extend([item, sorted(rows, key=lambda r: r["name"])])
        revision = hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
        values = dict(options=rows, can_install=facts["free_bytes"] >= native.INSTALL_BYTES
                      and (not facts["wsl"] or facts["custom"] and facts["vmp"] == 1),
                      revision=revision,
                      host={k: v for k, v in facts.items() if k not in ("account", "options", "boot")})
        if item:
            phase = item["phase"]
            if phase == "restart" and facts["boot"] == item["boot"]:
                return _reply("restart", state="restart", pending=phase, **values)
            if phase in ("restart", "system") and (not facts["wsl"] or facts["vmp"] != 1):
                return _reply("system_unknown", pending=phase, **values)
            if not facts["wsl"]:
                return _reply("changed", pending=phase, **values)
            if facts["vmp"] != 1:
                return _reply("vmp_unavailable", pending=phase, **values)
            if phase == "registering":
                # A name alone cannot prove that a registration after a lost reply is ours.
                values["can_install"] = False
                return _reply("register_unknown", state="select" if rows else "blocked",
                              pending=phase, **values)
            if phase in ("initialize", "complete"):
                _find(rows, item["name"], item["registration"] or None)
                if phase == "initialize":
                    values["can_install"] = True
                    return _reply("initialize", state="confirm", pending=phase, **values)
                values["can_install"] = False
        if facts["wsl"] and facts["vmp"] != 1:
            return _reply("vmp_unavailable", **values)
        # There is no independently trusted MSI or .wsl in this release. In
        # offline mode leave registration to the OS, never run a user file.
        if source and (not item or item["phase"] != "complete"):
            reason = None
            if not facts["wsl"] and source.system == "offline":
                reason = "system_offline"
            elif facts["wsl"] and source.distro == "offline":
                reason = "distro_offline"
            elif facts["wsl"] and source.distro == "web" and not facts.get("web_download"):
                reason = "web_unavailable"
            if reason:
                values["can_install"] = False
                return _reply(reason, state="select" if rows else "blocked", **values)
        if not values["can_install"] and not any(_supported(row) for row in rows):
            return _reply("windows_space" if facts["free_bytes"] < native.INSTALL_BYTES
                          else "unsupported_launcher", **values)
        if item and item["phase"] != "complete" and values["can_install"]:
            return _reply("register", state="confirm", pending="register", **values)
        if rows:
            return _reply("select", state="select", **values)
        return _reply("empty" if facts["wsl"] else "system", state="confirm", **values)

    def inspect(self):
        def read():
            source = self.sources.load() if self.sources else None
            facts = native.host()
            return self._view(facts, self._load(facts["account"]), source)
        return _guard(read)

    def resume(self):
        return self.inspect()

    def prepare(self, distro, *, confirmed=False, expected=None):
        if confirmed is not True:
            return _reply("cancelled", state="confirm")
        return _guard(lambda: self._prepare(distro, expected))

    def _prepare(self, distro, expected):
        source = self.sources.load() if self.sources else None
        facts = native.host()
        item = self._load(facts["account"])
        view = self._view(facts, item, source)
        if expected is not None:
            require(expected.get("revision") == view["revision"], "changed")
        if view["state"] in ("blocked", "restart") or (distro == "new" and
                view["code"] in ("web_unavailable", "system_offline", "distro_offline")):
            return view
        if source:
            source.check()
        if distro != "new":
            row = _find(facts["options"], distro)
            if not item or item["name"].casefold() != distro.casefold() or item["phase"] == "complete":
                return _reply("ready", state="ready", target=probe(row))
            # Our cloud-init file can affect first launch even if another
            # installer registered this name before our registration step.
            require(item["name"] == distro and item["phase"] in ("initialize", "registering"),
                    "cloud_conflict")
            if item["phase"] == "registering":
                require(expected is not None, "register_unknown")
            # A pending row in --list must pass the same first-boot checks below.
        elif view["pending"] == "registering":
            return view
        require(all(r["name"] != "new" for r in facts["options"]), "invalid_selection")
        if not item or item["phase"] not in ("initialize", "registering", "complete"):
            require(facts["free_bytes"] >= native.INSTALL_BYTES, "windows_space")
            require(not facts["wsl"] or facts["custom"], "unsupported_launcher")
        private_directory(self.directory, create=True)
        with _exclusive(self.directory):
            require(self._load(facts["account"]) == item, "changed")
            if not item:
                item = dict(name="ConfoNMR-26.04-" + secrets.token_hex(8), account=facts["account"],
                            boot=facts["boot"], registration="", phase="register")
            if not facts["wsl"]:
                if source:
                    source.check()
                self._save(item, "system")
                try:
                    code = native.install_system()
                except Blocked as exc:
                    if str(exc) == "elevation_declined":
                        # The system explicitly declined before creating a process.
                        self.record.unlink()
                    raise
                if code == 0:
                    current = native.host()
                    require(current["account"] == facts["account"], "changed")
                    if current["wsl"] and current["vmp"] == 1 and current["hypervisor"]:
                        self._save(item, "register")
                        return self._view(current, item, source)
                if code in (0, 3010):
                    self._save(item, "restart")
                    return _reply("restart", state="restart", pending="restart")
                raise Blocked(_install_issue(code, "system_unknown"))
            name = item["name"]
            cloud = Path.home() / ".cloud-init" / (name + ".user-data")
            if item["phase"] in ("initialize", "registering", "complete"):
                row = _find(facts["options"], name, item["registration"] or None)
                if item["phase"] != "complete":
                    _verify_cloud(cloud, item)
                # A timeout is not a receipt. Keep the journal unchanged if
                # checks on the explicitly reselected instance do not finish.
                target = probe(row, first=item["phase"] != "complete")
                # Completed instances keep the original v1 record for rollback.
                item.pop("cloud_id", None)
                self._save(item, "complete", registration=row["registration"])
                return _reply("ready", state="ready", target=target)
            require(name.casefold() not in {r["name"].casefold() for r in facts["options"]},
                    "cloud_conflict")
            if "cloud_id" not in item:
                self._save(item, "register")
                cloud.parent.mkdir(mode=0o700, exist_ok=True)
                checked(cloud.parent, folder=True)
                try:
                    with cloud.open("xb") as target:
                        # Persist ownership before writing. After a restart, only
                        # this exact file can be reused on fresh confirmation.
                        identity = _cloud_identity(os.fstat(target.fileno()))
                        self._save(item, "register", cloud_id=identity)
                        target.write(CLOUD)
                        target.flush()
                        os.fsync(target.fileno())
                except FileExistsError as exc:
                    raise Blocked("cloud_conflict") from exc
            _verify_cloud(cloud, item)
            if source:
                source.check()
            self._save(item, "registering")
            code = (native.register(name, web=True) if source and source.distro == "web"
                    else native.register(name))
            if type(code) is not int or code != 0:
                raise Blocked(_install_issue(code, "register_unknown"))
            row = _find(native.inventory(), name)
            self._save(item, "initialize", registration=row["registration"])
            return _reply("initialize", state="confirm", pending="initialize")
