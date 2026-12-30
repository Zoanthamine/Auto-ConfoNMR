"""Private S02 worker. Real SSH/SFTP, no SSH daemon, shell, agent or user account."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import sys

if __name__ == "__main__":
    if (not sys.flags.isolated or not sys.flags.no_site or len(sys.argv) != 3
            or os.getcwd() != "/" or os.environ.get("PATH") != ""):
        raise SystemExit("Use simlab.transport.replay()")
    sys.path.extend((sys.argv[1], str(Path(__file__).resolve().parents[1])))

import asyncssh as ssh
import cryptography

from simlab.transport import Boundary, DAMAGED, DIGEST, FIRST, HOST, INPUT, LAST, require, workspace


@contextmanager
def refuses(error):
    try:
        yield
    except error:
        return
    raise RuntimeError(f"expected {error.__name__}")


def public(key):
    return key.export_public_key().decode("ascii").strip()


def keypair():
    return ssh.generate_private_key("ssh-ed25519")


def host_record(port, key):
    return f"[{HOST}]:{port} {public(key)}\n".encode("ascii")


def client(port, record, user, key, *, challenge=None, route="direct"):
    if route != "direct":
        raise PermissionError("jump unavailable")
    # The Windows Proactor loop uses ConnectEx without a socket.connect audit event.
    # Explicit connection keeps the very same allow-list and measurement on both OSes.
    sock = None
    if sys.platform == "win32":
        sock = socket.create_connection((HOST, port), timeout=5)
        sock.setblocking(False)
    return ssh.connect(HOST, port, sock=sock, config=None, username=user, known_hosts=record,
                       client_keys=[key], client_factory=challenge or ssh.SSHClient,
                       public_key_auth=not challenge, kbdint_auth=bool(challenge),
                       agent_path=None, agent_forwarding=False, x11_forwarding=False,
                       x509_trusted_certs=None, x509_trusted_cert_paths=[],
                       gss_host=None, gss_kex=False, gss_auth=False, password_auth=False,
                       proxy_command=None, tunnel=None, login_timeout=5, connect_timeout=5)


class Login(ssh.SSHServer):
    def __init__(self, endpoint):
        self.endpoint = endpoint

    def connection_made(self, conn):
        self.conn = conn
        self.endpoint.sessions.add(conn)
        if conn.get_extra_info("peername")[0] != HOST:
            self.endpoint.rejected_peer = True
            conn.abort()

    def connection_lost(self, exc):
        self.endpoint.sessions.discard(self.conn)
        self.endpoint.challenged.discard(self.conn)

    def public_key_auth_supported(self):
        return self.endpoint.factors is None

    def validate_public_key(self, username, key):
        site = self.endpoint
        return username == site.user and site.authorized and not site.factors and key in site.keys

    def kbdint_auth_supported(self):
        return self.endpoint.factors is not None

    def get_kbdint_challenge(self, username, lang, submethods):
        if username != self.endpoint.user or not self.endpoint.authorized:
            return False
        return "simulation", "", "", [("first", False), ("second", False)]

    def validate_kbdint_response(self, username, responses):
        site = self.endpoint
        if username == site.user and site.authorized and site.factors and responses == site.factors:
            site.challenged.add(self.conn)
            return True
        return False

    def auth_completed(self):
        self.endpoint.authenticated.append(self.conn.get_extra_info("username"))


class Files(ssh.SFTPServer):
    """Only two names are accessible. All inherited pathname operations are denied."""
    def __init__(self, channel, endpoint):
        super().__init__(channel)
        self.site = endpoint

    def map_path(self, path):
        raise ssh.SFTPPermissionDenied("path denied")

    def authorize(self):
        site = self.site
        subject = self.connection.get_extra_info("username")
        if (not site.authorized or subject != site.user or
                (site.factors is not None and self.connection not in site.challenged)):
            raise ssh.SFTPPermissionDenied("session no longer authorized")
        site.lab.check()
        return subject

    def read(self, file_obj, offset, size):
        self.authorize()
        return super().read(file_obj, offset, size)

    def fstat(self, file_obj):
        self.authorize()
        return super().fstat(file_obj)

    def fstatvfs(self, file_obj):
        raise ssh.SFTPPermissionDenied("filesystem information denied")

    def fsync(self, file_obj):
        self.authorize()
        return super().fsync(file_obj)

    def fsetstat(self, file_obj, attrs):
        raise ssh.SFTPPermissionDenied("attributes denied")

    def open(self, path, pflags, attrs):
        site = self.site
        self.authorize()
        if path == b"/stage" and pflags == ssh.FXF_READ | ssh.FXF_WRITE and not site.activations:
            fd = os.open(site.stage, os.O_RDWR | os.O_NOFOLLOW)
            return os.fdopen(fd, "r+b", buffering=0)
        if path == b"/snapshot" and pflags == ssh.FXF_READ and site.activations:
            fd = os.open(site.snapshot, os.O_RDONLY | os.O_NOFOLLOW)
            return os.fdopen(fd, "rb", buffering=0)
        raise ssh.SFTPPermissionDenied("path or mode denied")

    def write(self, file_obj, offset, data):
        site = self.site
        subject = self.authorize()
        if site.activations:
            raise ssh.SFTPPermissionDenied("write denied")
        if offset + len(data) > len(INPUT):
            raise ssh.SFTPFailure("quota")
        if (offset, data) not in {(0, FIRST), (len(FIRST), LAST), (len(FIRST), DAMAGED)}:
            raise ssh.SFTPPermissionDenied("not fixture data")
        if offset and os.fstat(file_obj.fileno()).st_size < offset:
            raise ssh.SFTPPermissionDenied("gap")
        n = super().write(file_obj, offset, data)
        site.writes.append((subject, offset, n))
        return n

    def rename(self, oldpath, newpath):
        site = self.site
        self.authorize()
        if (oldpath, newpath) != (b"/stage", b"/snapshot") or site.activations:
            raise ssh.SFTPPermissionDenied("no replacements")
        content = site.stage.read_bytes()
        if sha256(content).hexdigest() != DIGEST:
            raise ssh.SFTPPermissionDenied("not the complete original")
        site.stage.rename(site.snapshot)
        site.lab.entries[site.snapshot] = site.lab.entries.pop(site.stage)
        site.activations.append(site.snapshot.read_bytes())


class Site:
    def __init__(self, lab):
        self.lab = lab
        self.user = "simulation-" + secrets.token_hex(8)
        self.key = keypair()
        self.keys = [self.key.convert_to_public()]
        self.authorized = True
        self.factors = None
        self.sessions = set()
        self.challenged = set()
        self.rejected_peer = False
        self.authenticated = []
        self.writes = []
        self.activations = []
        work = lab.root / "work"
        work.mkdir()
        lab.remember(work)
        self.stage = work / "stage"
        self.stage.touch(mode=0o600)
        lab.remember(self.stage)
        self.snapshot = work / "snapshot"
        shared = work / "shared"
        shared.mkdir(mode=0o555)
        lab.remember(shared)
        sentinel = lab.root / "sentinel"
        sentinel.write_bytes(b"untouched")
        self.sentinel = lab.remember(sentinel)
        link = work / "escape"
        link.symlink_to(sentinel)
        lab.remember(link)

    @asynccontextmanager
    async def serve(self, sock, hostkey):
        async with ssh.listen(sock=sock.dup(), config=None, server_host_keys=[hostkey],
                              server_factory=lambda: Login(self), sftp_version=3,
                              sftp_factory=lambda channel: Files(channel, self),
                              allow_pty=False, agent_forwarding=False, x11_forwarding=False,
                              accept_env=[],
                              gss_host=None, gss_kex=False, gss_auth=False, login_timeout=5,
                              password_auth=False, allow_scp=False):
            try:
                yield
            finally:
                for conn in list(self.sessions):
                    conn.close()
                    await conn.wait_closed()
                require(not self.sessions and not self.rejected_peer, "unexpected SSH peer or leak")

    def pin(self, port, hostkey, name):
        self.lab.check()
        require(re.fullmatch(r"known_hosts\.[a-z]+", name), "invalid host record")
        pin = self.lab.root / name
        with pin.open("xb") as file:
            self.lab.remember(pin)
            file.write(host_record(port, hostkey))
            os.fchmod(file.fileno(), 0o400)
        return pin


async def identity_checks(site, port, old_record, new_record):
    events = ["pinned"]
    with refuses(ssh.HostKeyNotVerifiable):
        async with client(port, str(old_record), site.user, site.key):
            pass
    events.append("host-changed:verify-again")

    def connect(user=site.user, key=site.key, **kwargs):
        return client(port, str(new_record), user, key, **kwargs)

    with refuses(ssh.PermissionDenied):
        async with connect(user=site.user + "-other"):
            pass
    events.append("account-denied")
    with refuses(ssh.PermissionDenied):
        async with connect(key=keypair()):
            pass
    events.append("key-denied")
    site.authorized = False
    with refuses(ssh.PermissionDenied):
        async with connect():
            pass
    events.append("revoked")
    site.authorized = True

    class Answer(ssh.SSHClient):
        def kbdint_auth_requested(self):
            return ""

        def kbdint_challenge_received(self, name, instructions, lang, prompts):
            require(name == "simulation" and len(prompts) == 2, "wrong challenge")
            return answers

    site.factors = [secrets.token_hex(16), secrets.token_hex(16)]
    answers = [site.factors[0], "invalid"]
    with refuses(ssh.PermissionDenied):
        async with connect(challenge=Answer):
            pass
    events.append("second-factor-denied")
    answers = site.factors.copy()
    async with connect(challenge=Answer):
        require(site.authenticated == [site.user, site.user], "wrong challenge subject")
    site.factors = None
    events.append("simulated-challenge-ok")
    with refuses(PermissionError):
        connect(route="missing-jump")
    events.append("jump-unavailable")
    async with connect() as conn:
        with refuses(ssh.ChannelOpenError):
            await conn.run("simulation")
        with refuses(ssh.ChannelOpenError):
            await conn.open_connection(HOST, port)
    events.append("same-subject")
    require(site.authenticated == [site.user] * 3, "unrecognized SSH subject")
    require(not site.writes and not site.stage.stat().st_size, "write during authentication")
    return dict(events=events, wrong_subject_writes=sum(w[0] != site.user for w in site.writes),
                uploads=len(site.writes))


async def check_revocation(site, sftp, handle, name, mode):
    site.authorized = False
    try:
        with refuses(ssh.SFTPPermissionDenied):
            await handle.read(1, 0)
        with refuses(ssh.SFTPPermissionDenied):
            await handle.stat()
        with refuses(ssh.SFTPPermissionDenied):
            async with sftp.open(name, mode):
                pass
        if name == "/stage":
            with refuses(ssh.SFTPPermissionDenied):
                await handle.write(LAST, len(FIRST))
            with refuses(ssh.SFTPPermissionDenied):
                await sftp.rename("/stage", "/snapshot")
    finally:
        site.authorized = True


async def transfers(site, port, record):
    def connect():
        return client(port, str(record), site.user, site.key)

    events = []
    async with connect() as conn, conn.start_sftp_client() as sftp:
        for path, event in [("/shared/input", "read-only"), ("/escape", "link"),
                            ("/../sentinel", "traversal")]:
            with refuses(ssh.SFTPPermissionDenied):
                async with sftp.open(path, "wb"):
                    pass
            events.append(event + "-denied")
        async with sftp.open("/stage", "r+b") as stage:
            with refuses(ssh.SFTPFailure):
                await stage.write(FIRST, len(INPUT))
            events.append("quota-denied")
            with refuses(ssh.SFTPPermissionDenied):
                await stage.write(b"arbitrary", 0)
            events.append("unknown-data-denied")
            await stage.write(FIRST, 0)
        with refuses(ssh.SFTPPermissionDenied):
            await sftp.rename("/stage", "/snapshot")
        events.append("partial-denied")
        conn.abort()
    require(site.stage.read_bytes() == FIRST and not site.snapshot.exists(), "interruption mismatch")
    events.append("disconnected")
    async with connect() as conn, conn.start_sftp_client() as sftp:
        async with sftp.open("/stage", "r+b") as stage:
            require(await stage.read(len(INPUT), 0) == INPUT[:len(FIRST)], "resume mismatch")
            events.append("prefix-verified")
            await stage.write(DAMAGED, len(FIRST))
            wrong = await stage.read(len(INPUT), 0)
            require(len(wrong) == len(INPUT) and wrong != INPUT, "wrong damage fixture")
            with refuses(ssh.SFTPPermissionDenied):
                await sftp.rename("/stage", "/snapshot")
            require(not site.snapshot.exists(), "corrupt snapshot")
            events.append("same-size-digest-denied")
            await stage.write(LAST, len(FIRST))
            require(await stage.read(len(INPUT), 0) == INPUT, "wrong original")
            await check_revocation(site, sftp, stage, "/stage", "r+b")
            await sftp.rename("/stage", "/snapshot")
            with refuses(ssh.SFTPPermissionDenied):
                await stage.write(DAMAGED, len(FIRST))
        async with sftp.open("/snapshot", "rb") as snapshot:
            require(await snapshot.read(len(INPUT) + 1, 0) == INPUT, "wrong snapshot")
            await check_revocation(site, sftp, snapshot, "/snapshot", "rb")
        events.append("original-frozen")
    require(site.sentinel.read_bytes() == b"untouched" and site.activations == [INPUT],
            "outside mutation or invalid activation")
    require(site.writes == [(site.user, 0, len(FIRST)), (site.user, len(FIRST), len(DAMAGED)),
                            (site.user, len(FIRST), len(LAST))], "unexpected upload")
    return dict(events=events, bad_activations=sum(v != INPUT for v in site.activations),
                writes=[[o, n] for _, o, n in site.writes],
                interrupted_at=len(FIRST), digest=sha256(site.snapshot.read_bytes()).hexdigest(),
                bytes=sum(n for _, _, n in site.writes), quota=len(INPUT))


async def cross_check(site, port, hostkey):
    # Only public keys pass through the anonymous pipes to the Windows controller.
    request = json.loads(await asyncio.to_thread(sys.stdin.readline, 2048))
    peer = ssh.import_public_key(request["public"])
    site.keys.append(peer)
    print(json.dumps(dict(port=port, user=site.user, host=public(hostkey))), flush=True)
    reply = await asyncio.to_thread(sys.stdin.readline, 256)
    require(reply.strip() == "checked", "Windows verification failed")
    require(site.authenticated == [site.user] * 6, "Windows subject mismatch")


async def interruption(monitor):
    with workspace() as lab, socket.socket() as sock:
        os.environ["HOME"] = str(lab.root)
        sock.bind((HOST, 0))
        port = monitor.port = sock.getsockname()[1]
        site, hostkey = Site(lab), keypair()
        pin = site.pin(port, hostkey, "known_hosts.initial")
        with refuses(FileExistsError):
            site.pin(port, keypair(), "known_hosts.initial")
        require(pin.read_bytes() == host_record(port, hostkey), "pin overwritten")
        with refuses(InterruptedError):
            async with site.serve(sock, hostkey):
                site.factors = [secrets.token_hex(16), secrets.token_hex(16)]
                with refuses(ssh.PermissionDenied):
                    async with client(port, str(pin), site.user, site.key):
                        pass
                site.factors = None
                async with client(port, str(pin), site.user, site.key) as conn:
                    async with conn.start_sftp_client() as sftp:
                        async with sftp.open("/stage", "r+b") as stage:
                            await stage.write(FIRST, 0)
                            raise InterruptedError("fixture interruption")
        require(site.stage.read_bytes() == FIRST and not site.activations, "bad interruption")
    return dict(removed=lab.removed, sessions=len(site.sessions), bytes=len(FIRST))


async def linux(monitor, dual):
    with workspace() as lab, socket.socket() as sock:
        os.environ["HOME"] = str(lab.root)
        sock.bind((HOST, 0))
        port = monitor.port = sock.getsockname()[1]
        site = Site(lab)
        first, second = keypair(), keypair()
        old_record = site.pin(port, first, "known_hosts.initial")
        async with site.serve(sock, first):
            async with client(port, str(old_record), site.user, site.key) as conn:
                require(conn.get_server_host_key() == first.convert_to_public(), "host key mismatch")
                handshake = dict(server=conn.get_extra_info("server_version"),
                                 cipher=conn.get_extra_info("send_cipher"),
                                 key=first.get_algorithm())
                async with conn.start_sftp_client() as sftp:
                    handshake["sftp"] = sftp.version
        async with site.serve(sock, second):
            current = site.pin(port, second, "known_hosts.reverified")
            identity = await identity_checks(site, port, old_record, current)
            require(old_record.read_bytes() == host_record(port, first), "host pin overwritten")
            transfer = await transfers(site, port, current)
            transfer["accepted"] = monitor.accepted
            if dual:
                await cross_check(site, port, second)
        before = sorted(p.name for p in lab.entries if p != lab.root)
    return {"SIM-02": identity, "SIM-06": transfer, "handshake": handshake,
            "versions": dict(python=sys.version.split()[0], asyncssh=ssh.__version__,
                             cryptography=cryptography.__version__,
                             os=platform.freedesktop_os_release()["PRETTY_NAME"]),
            "cleanup": dict(before=before, removed=lab.removed, sessions=len(site.sessions))}


async def main():
    require(sys.platform == "linux" and os.getuid() != 0 and hasattr(os, "O_PATH"), "requires unprivileged Linux")
    monitor = Boundary()
    sys.addaudithook(monitor)
    sys.audit("transport.check", monitor)
    async with asyncio.timeout(40):
        if sys.argv[2:] == ["interrupted"]:
            result = await interruption(monitor)
        else:
            require(sys.argv[2:] in (["replay"], ["dual"]), "unknown transport test")
            result = await linux(monitor, sys.argv[2:] == ["dual"])
    sys.audit("transport.check", monitor)
    result["isolation"] = monitor.report()
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
