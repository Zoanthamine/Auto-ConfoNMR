"""Optional Windows controller for the same live Ubuntu test endpoint."""
import asyncio
import json
import os
from pathlib import Path
import sys


async def run():
    if (sys.platform != "win32" or not sys.flags.isolated or not sys.flags.no_site
            or len(sys.argv) != 4):
        raise SystemExit("Windows: python -I -S -B transport_windows.py WHEELS LINUX_PY LINUX_WHEELS")
    win_deps, interpreter, linux_deps = sys.argv[1:]
    source = Path(__file__).resolve()
    endpoint = source.with_name("transport_endpoint.py")
    root = os.environ["SystemRoot"]
    wsl = Path(root, "System32", "wsl.exe")
    os.chdir(wsl.parent)
    os.environ.clear()
    os.environ.update(SystemRoot=root, USERNAME="simulation", USERPROFILE=r"C:\nonexistent",
                      HOME=r"C:\nonexistent", PATH="")
    sys.path.extend((win_deps, str(source.parents[1])))
    from simlab.transport import Boundary, INPUT, require
    from simlab.transport_endpoint import client, host_record, keypair, public, refuses, ssh

    worker = "/mnt/" + source.drive[0].lower() + endpoint.as_posix()[2:]
    proc = await asyncio.create_subprocess_exec(
        wsl, "-d", "Ubuntu", "--cd", "/", "-e", "/usr/bin/env", "-i", "PATH=",
        "USER=simulation", "HOME=/nonexistent", "LC_ALL=C.UTF-8", interpreter, "-I", "-S",
        "-B", "-X", "utf8", worker, linux_deps, "dual",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    monitor = Boundary()
    sys.addaudithook(monitor)
    sys.audit("transport.check", monitor)
    try:
        key = keypair()
        proc.stdin.write(json.dumps(dict(public=public(key))).encode() + b"\n")
        server = json.loads(await proc.stdout.readline())
        port = monitor.port = server["port"]
        require(type(port) is int and 1024 < port < 65536, "invalid test port")
        record = host_record(port, ssh.import_public_key(server["host"]))
        with refuses(ssh.HostKeyNotVerifiable):
            async with client(port, host_record(port, keypair()), server["user"], key):
                pass
        async with client(port, record, server["user"], key) as conn:
            async with conn.start_sftp_client() as sftp:
                async with sftp.open("/snapshot", "rb") as snapshot:
                    data = await snapshot.read(len(INPUT) + 1, 0)
                require(data == INPUT, "Windows readback mismatch")
                with refuses(ssh.SFTPPermissionDenied):
                    async with sftp.open("/snapshot", "wb"):
                        pass
        sys.audit("transport.check", monitor)
        proc.stdin.write(b"checked\n")
        report = json.loads(await proc.stdout.readline())
        require(await proc.wait() == 0, "Ubuntu endpoint failed")
        report["windows"] = dict(python=sys.version.split()[0], asyncssh=ssh.__version__,
                                 read=len(data), pin_change="rejected", overwrite="rejected",
                                 isolation=monitor.report())
        print(json.dumps(report, sort_keys=True))
    finally:
        proc.stdin.close()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 10)
            except TimeoutError:
                proc.kill()
                await proc.wait()


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(run(), 60))
