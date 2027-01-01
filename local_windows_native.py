"""B07. Windows-only primitives for a trusted, non-elevated desktop host."""
import ctypes
from ctypes import wintypes as w
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
NEW = re.compile(r"ConfoNMR-26\.04-[0-9a-f]{16}")
DIGEST = re.compile("[a-f0-9]{64}")
INSTALL_BYTES = 8 << 30


class Blocked(ValueError):
    """Public codes are independent of localized command output and private paths."""


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def _limits(kernel):
    class Memory(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                    ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                    ("rest", ctypes.c_uint64 * 5)]

    memory = Memory(ctypes.sizeof(Memory))
    process, system = ctypes.c_size_t(), ctypes.c_size_t()
    require(kernel.GlobalMemoryStatusEx(ctypes.byref(memory))
            and 0 < memory.available <= memory.total, "host_memory_unknown")
    require(kernel.GetProcessAffinityMask(w.HANDLE(-1), ctypes.byref(process), ctypes.byref(system))
            and process.value and process.value & system.value == process.value, "host_cpu_unknown")
    return dict(host_available_bytes=memory.available, site_cores=process.value.bit_count())


def windows_limits():
    """Live Windows physical RAM and allowed logical CPUs of this process's primary group."""
    require(os.name == "nt", "windows_required")
    return _limits(ctypes.windll.kernel32)


def _sid():
    adv, kernel = ctypes.windll.advapi32, ctypes.windll.kernel32
    token, length, text = w.HANDLE(), w.DWORD(), w.LPWSTR()
    if not adv.OpenProcessToken(w.HANDLE(-1), 8, ctypes.byref(token)):
        raise Blocked("account_unknown")
    try:
        data = ctypes.create_string_buffer(1024)
        if (not adv.GetTokenInformation(token, 1, data, len(data), ctypes.byref(length))
                or not adv.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(data),
                                                ctypes.byref(text))):
            raise Blocked("account_unknown")
        try:
            return text.value
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


def _sddl(descriptor):
    """Use the same Windows SID aliases for both sides of the comparison."""
    adv, kernel = ctypes.windll.advapi32, ctypes.windll.kernel32
    text = w.LPWSTR()
    # OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    require(adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        descriptor, 1, 5, ctypes.byref(text), None), "acl_unknown")
    try:
        return text.value
    finally:
        kernel.LocalFree(text)


def _same_principals(expected, actual):
    """Never rely on textual aliases alone for the owner or access entries."""
    adv = ctypes.windll.advapi32

    def read(descriptor):
        owner, dacl = ctypes.c_void_p(), ctypes.c_void_p()
        defaulted, present = w.BOOL(), w.BOOL()
        require(adv.GetSecurityDescriptorOwner(
            descriptor, ctypes.byref(owner), ctypes.byref(defaulted)), "acl_unknown")
        require(owner.value and adv.IsValidSid(owner), "unsafe_acl")
        require(adv.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)),
            "acl_unknown")
        require(present.value and dacl.value and adv.IsValidAcl(dacl), "unsafe_acl")
        info = (w.DWORD * 3)()  # ACL_SIZE_INFORMATION, starting with AceCount
        require(adv.GetAclInformation(
            dacl, ctypes.byref(info), ctypes.sizeof(info), 2), "acl_unknown")
        require(info[0] == 2, "unsafe_acl")
        entries = []
        for index in range(2):
            entry = ctypes.c_void_p()
            require(adv.GetAce(dacl, index, ctypes.byref(entry)), "acl_unknown")
            # For a validated ACL the ACE_HEADER size includes its entire SID.
            size = int.from_bytes(ctypes.string_at(entry, 4)[2:], "little")
            entries.append(ctypes.string_at(entry, size))
        return owner, entries

    owner, rules = read(expected)
    found, observed = read(actual)
    return bool(adv.EqualSid(owner, found)) and rules == observed


def _private_acl(path, create):
    """Create protected DACL at birth. Never take ownership or alter an existing ACL."""
    class Attributes(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]

    adv, kernel = ctypes.windll.advapi32, ctypes.windll.kernel32
    sid = _sid()
    sddl = f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)"
    expected, actual = ctypes.c_void_p(), ctypes.c_void_p()
    require(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, 1, ctypes.byref(expected), None), "acl_unknown")
    try:
        canonical = _sddl(expected)
        if create:
            attributes = Attributes(ctypes.sizeof(Attributes), expected, False)
            require(kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)), "directory_failed")
        require(not adv.GetNamedSecurityInfoW(
            str(path), 1, 5, None, None, None, None, ctypes.byref(actual)), "acl_unknown")
        try:
            require(_sddl(actual) == canonical and _same_principals(expected, actual), "unsafe_acl")
        finally:
            kernel.LocalFree(actual)
    finally:
        kernel.LocalFree(expected)


def checked(path, *, folder=False):
    meta = path.lstat()
    require(not (getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and (stat.S_ISDIR(meta.st_mode) if folder else
                 stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1), "unsafe_path")
    return meta


def private_directory(path, *, create=False):
    path = Path(path)
    require(path.is_absolute() and path.name and ".." not in path.parts
            and not path.drive.startswith("\\") and ":" not in path.name
            and not path.name.endswith((" ", ".")), "unsafe_path")
    for parent in reversed(path.parents):
        checked(parent, folder=True)
    missing = create and not os.path.lexists(path)
    if not missing:
        checked(path, folder=True)
    if os.name == "nt":
        _private_acl(path, missing)
    else:  # Isolated fixtures for the portable state machine.
        if missing:
            path.mkdir(mode=0o700)
        meta = checked(path, folder=True)
        require(meta.st_uid == os.getuid() and not meta.st_mode & 0o077, "unsafe_acl")
    checked(path, folder=True)
    return path


def launcher():
    require(os.name == "nt", "windows_required")
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    require(0 < n < len(buf), "windows_unknown")
    return Path(buf.value) / "wsl.exe"


def process_options(exe):
    system = exe.parent
    return dict(cwd=system, env={"SystemRoot": str(system.parent), "PATH": str(system)},
                shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def run(*args, timeout=25, data=b""):
    exe = launcher()
    try:
        return subprocess.run([exe, *args], input=data, timeout=timeout, capture_output=True,
                              **process_options(exe))
    except subprocess.TimeoutExpired as exc:
        raise Blocked("timeout") from exc


def _text(result):
    data = result.stdout
    require(len(data) <= 262144, "invalid_reply")
    return data.decode("utf-16-le" if b"\0" in data else "utf-8").lstrip("\ufeff").strip()


def _os_features():
    # PF_VIRT_FIRMWARE_ENABLED may be false under an active hypervisor.
    script = """
$ErrorActionPreference='Stop'
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$sys = Get-CimInstance Win32_ComputerSystem
$os = Get-CimInstance Win32_OperatingSystem
$vmp = Get-CimInstance Win32_OptionalFeature -Filter "Name='VirtualMachinePlatform'"
@{x64=($cpu.Architecture -eq 9); desktop=($os.ProductType -eq 1)
  hypervisor=$sys.HypervisorPresent; firmware=$cpu.VirtualizationFirmwareEnabled
  boot=$os.LastBootUpTime.ToFileTimeUtc().ToString(); vmp=$vmp.InstallState} | ConvertTo-Json -Compress
"""
    exe = launcher()
    ps = exe.parent / "WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                            input=b"", capture_output=True, timeout=25, **process_options(exe))
    require(not result.returncode, "features_unavailable")
    return json.loads(result.stdout)


def _registry(key, name, default=None):
    import winreg
    try:
        return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return default


def _allowed():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"Software\Policies\WSL") as key:
            return _registry(key, "AllowWSL", 1) == 1
    except FileNotFoundError:
        return True


def registrations():
    """Bind the name to this Windows account, distribution GUID and disk location."""
    import winreg
    try:
        registry = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                  r"Software\Microsoft\Windows\CurrentVersion\Lxss")
    except FileNotFoundError:
        return {}
    rows = {}
    with registry:
        sid = _sid()
        for index in range(winreg.QueryInfoKey(registry)[0]):
            key = winreg.EnumKey(registry, index)
            with winreg.OpenKey(registry, key) as item:
                name = _registry(item, "DistributionName")
                if not name:
                    continue
                require(name.casefold() not in {n.casefold() for n in rows}, "ambiguous_registration")
                location = _registry(item, "BasePath")
                require(isinstance(location, str) and location, "registration_unknown")
                identity = json.dumps([sid, key, name, location, _registry(item, "VhdFileName")])
                rows[name] = dict(name=name, version=_registry(item, "Version", 0),
                                  flavor=_registry(item, "Flavor", ""),
                                  registration=sha256(identity.encode()).hexdigest())
    return rows


def _names(*flags):
    proc = run("--list", "--quiet", *flags)
    require(proc.returncode == 0, "list_failed")
    return set(_text(proc).splitlines())


def inventory():
    require(_allowed(), "policy")
    rows = registrations()
    if not rows:
        return []
    listed = _names()
    running = _names("--running")
    require(set(rows) == listed and running <= listed, "registration_pending")
    return [dict(row, running=name in running) for name, row in rows.items()]


def _service_present():
    import winreg
    for service in ("WslService", "LxssManager"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                rf"SYSTEM\CurrentControlSet\Services\{service}"):
                return True
        except FileNotFoundError:
            pass
    return False


def _web_install(help_text):
    """The same option under --update does not establish support for --install."""
    indent = None
    for line in help_text.expandtabs().splitlines():
        body = line.lstrip()
        if not body.startswith("--"):
            continue
        level = len(line) - len(body)
        if indent is not None and level <= indent:
            break
        if re.match(r"--install(?:\s|,|$)", body):
            indent = level
        elif indent is not None and re.match(r"--web-download(?:\s|,|$)", body):
            return True
    return False


def host():
    require(os.name == "nt", "windows_required")
    require(sys.getwindowsversion().build >= 22000 and sys.maxsize > 2**32, "windows11_x64")
    require(_allowed(), "policy")
    details = _os_features()
    require(details["x64"] and details["desktop"], "windows11_x64")
    require(details["hypervisor"] or details["firmware"], "virtualization")
    require(launcher().is_file(), "launcher_missing")
    # On a clean machine wsl.exe can be an interactive installer stub.
    # Never invoke it for discovery without evidence of an installed service.
    have_wsl = _service_present()
    if have_wsl:
        version = run("--version")
        status = run("--status")
        if version.returncode and status.returncode:
            for proc in (version, status):
                if proc.returncode & 0xffffffff in (5, 0x80070005, 0x800704EC):
                    raise Blocked("access_denied")
            raise Blocked("wsl_unavailable")
    else:
        require(not registrations(), "wsl_unavailable")
    help_result = run("--help") if have_wsl else None
    flags = _text(help_result) if help_result is not None and not help_result.returncode else ""
    volume = Path.home()
    return dict(build=sys.getwindowsversion().build, account=sha256(_sid().encode()).hexdigest(),
                boot=details["boot"], vmp=details["vmp"], hypervisor=details["hypervisor"],
                firmware=details["firmware"], policy=True, wsl=have_wsl,
                custom=all(v in flags for v in ("--name", "--no-launch", "--version")),
                web_download=_web_install(flags),
                free_bytes=shutil.disk_usage(volume).free, options=inventory() if have_wsl else [])


def install_system():
    """The sole UAC action has no arguments from a request or recovery file."""
    class ShellInfo(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("mask", w.ULONG), ("hwnd", w.HWND), ("verb", w.LPCWSTR),
                    ("file", w.LPCWSTR), ("params", w.LPCWSTR), ("folder", w.LPCWSTR),
                    ("show", w.INT), ("instance", w.HINSTANCE), ("id_list", w.LPVOID),
                    ("cls", w.LPCWSTR), ("cls_key", w.HKEY), ("hotkey", w.DWORD),
                    ("icon", w.HANDLE), ("process", w.HANDLE)]
    exe = launcher()
    info = ShellInfo(ctypes.sizeof(ShellInfo), 0x40, None, "runas", str(exe),
                     "--install --no-distribution", str(exe.parent), 1)
    kernel = ctypes.windll.kernel32
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        raise Blocked("elevation_declined" if kernel.GetLastError() == 1223 else "elevation_failed")
    handle = w.HANDLE(info.process)
    require(handle.value, "system_unknown")
    try:
        require(kernel.WaitForSingleObject(handle, 900000) == 0, "system_unknown")
        code = w.DWORD()
        require(kernel.GetExitCodeProcess(handle, ctypes.byref(code)), "system_unknown")
        return code.value
    finally:
        kernel.CloseHandle(handle)


def register(name, *, web=False):
    require(NEW.fullmatch(name), "invalid_selection")
    require(type(web) is bool, "invalid_selection")
    return run("--install", "Ubuntu-26.04", "--name", name, "--version", "2",
               "--no-launch", *(["--web-download"] if web else []), timeout=1200).returncode
