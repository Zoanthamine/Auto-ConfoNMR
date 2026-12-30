"""Opt-in Linux S02 wire check of the B26/B27 client. No host arguments.

Run with an isolated interpreter, no PATH, in /, passing the reviewed transport
dependency directory. Only generated test keys, an in-memory MFA challenge and a
read-only public capabilities manifest cross this disposable SSH connection.
"""
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import socket
import sys


if (__name__ != "__main__" or not sys.flags.isolated or not sys.flags.no_site or
        len(sys.argv) != 2 or sys.platform != "linux" or os.getuid() == 0 or
        os.getcwd() != "/" or os.environ.get("PATH") != ""):
    raise SystemExit("Run the isolated Linux S02 site worker only")
source = Path(__file__).resolve()
sys.path.extend((sys.argv[1], str(source.parents[1]), str(source.parents[2])))
from pbs_access import Access, ENTRY, Handshake, Operation, Registration, Storage
from simlab.transport import Boundary, HOST, require, workspace
from simlab.transport_endpoint import Files, Login, Site, client, keypair, refuses, ssh


class Capabilities(Files):
    def open(self, path, pflags, attrs):
        self.authorize()
        if path != b"/capabilities" or pflags != ssh.FXF_READ:
            raise ssh.SFTPPermissionDenied("read-only capabilities only")
        return os.fdopen(os.open(self.site.metadata, os.O_RDONLY | os.O_NOFOLLOW), "rb")

    def rename(self, oldpath, newpath):
        raise ssh.SFTPPermissionDenied("read-only capabilities only")

    def write(self, file_obj, offset, data):
        raise ssh.SFTPPermissionDenied("read-only capabilities only")


def pin(key):
    return sha256(key.export_public_key()).hexdigest()


class Live:
    def __init__(self, conn, info):
        self.conn = conn
        self.info = info

    def handshake(self):
        if self.conn.is_closed():
            raise ConnectionError("disconnected")
        return Handshake(self.info["site"], self.conn.get_extra_info("username"),
                         (pin(self.conn.get_server_host_key()),), True, False, 60,
                         self.info["scheduler"], self.info["client"], tuple(self.info["versions"]),
                         frozenset(self.info["grants"]), Storage(**self.info["storage"]))

    def close(self):
        self.conn.close()


async def exercise(monitor):
    with workspace() as lab, socket.socket() as sock:
        os.environ["HOME"] = str(lab.root)
        sock.bind((HOST, 0))
        monitor.port = port = sock.getsockname()[1]
        site, key = Site(lab), keypair()
        reg = Registration("lab.invalid", site.user, (pin(key),), "test-register")
        access = Access(reg, "project", lambda: 1)
        op = Operation(reg.site, reg.owner, "project", ENTRY, "status", "original-request", 45)
        trusted = site.pin(port, key, "known_hosts.reviewed")
        wrong = site.pin(port, keypair(), "known_hosts.wrong")
        site.factors = [secrets.token_hex(16), secrets.token_hex(16)]
        info = dict(site=reg.site, scheduler="pbs", client=True, versions=[ENTRY],
                    grants=["check", "status"], queues=["sim-cpu"], software=["xtb"],
                    storage=vars(Storage(True, True, True, True, True, True, True, 1024)))
        file = lab.root / "capabilities"
        file.write_bytes(json.dumps(info).encode("ascii"))
        site.metadata = lab.remember(file)

        class MFA(ssh.SSHClient):
            def kbdint_auth_requested(self):
                return ""

            def kbdint_challenge_received(self, name, instructions, lang, prompts):
                require(name == "simulation" and len(prompts) == 2, "unapproved factor prompt")
                return answers

        def login(record=trusted, owner=site.user):
            return client(port, str(record), owner, site.key, challenge=MFA)

        async with ssh.listen(sock=sock.dup(), config=None, server_host_keys=[key],
                              server_factory=lambda: Login(site), sftp_version=3,
                              sftp_factory=lambda channel: Capabilities(channel, site),
                              allow_pty=False, agent_forwarding=False, x11_forwarding=False,
                              accept_env=[], gss_host=None, gss_kex=False, gss_auth=False,
                              login_timeout=5, password_auth=False, allow_scp=False):
            answers = ["invalid", "invalid"]
            with refuses(ssh.HostKeyNotVerifiable):
                async with login(wrong):
                    pass
            with refuses(ssh.PermissionDenied):
                async with login(owner="other"):
                    pass
            with refuses(ssh.PermissionDenied):
                async with login():
                    pass
            require(not site.authenticated, "unverified login")
            answers = list(site.factors)
            for action in ("disconnect", "logout"):
                async with login() as conn:
                    async with conn.start_sftp_client() as sftp:
                        async with sftp.open("/capabilities", "rb") as data:
                            actual = json.loads(await data.read(4096))
                        require(info == actual, "changed handshake")
                        with refuses(ssh.SFTPPermissionDenied):
                            async with sftp.open("/stage", "r+b"):
                                pass
                    with refuses(ssh.ChannelOpenError):
                        await conn.run("simulation")
                    access.connect(Live(conn, actual))
                    require(access.authorize(op)["request"] == "original-request", "request changed")
                    if action == "disconnect":
                        conn.abort()
                        await conn.wait_closed()
                    else:
                        access.disconnect()
                    with refuses(PermissionError):
                        access.authorize(op)
            require(site.authenticated == [site.user] * 2 and not site.writes, "wire count mismatch")
            for session in tuple(site.sessions):
                await session.wait_closed()
            require(not site.sessions and not site.rejected_peer, "unexpected active channel")
    return dict(removed=lab.removed, sessions=len(site.sessions), successful=2,
                denied=["fingerprint", "account", "factor", "command", "write", "disconnected",
                        "logged-out"], resumed="original-request", writes=len(site.writes),
                queues=actual["queues"], software=actual["software"])


async def main():
    monitor = Boundary()
    sys.addaudithook(monitor)
    sys.audit("transport.check", monitor)
    result = await asyncio.wait_for(exercise(monitor), 35)
    sys.audit("transport.check", monitor)
    result["isolation"] = monitor.report()
    print(json.dumps(result, sort_keys=True))


asyncio.run(main())
