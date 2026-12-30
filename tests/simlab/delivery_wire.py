"""Run B37 over a disposable S02 SSH/SFTP channel. Linux, -I, no external targets."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile

if __name__ != "__main__" or not sys.flags.isolated or sys.platform != "linux" or os.getuid() == 0:
    raise SystemExit("Use an isolated unprivileged Linux worker")
if sys.argv[1:]:
    raise SystemExit("This fixture accepts no arguments")
sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (2, 1)]

from simlab.delivery_flow import DeliveryLab
from simlab.transport import Boundary, HOST, require, workspace
from simlab.transport_endpoint import Site, client, keypair, refuses


async def exercise(monitor):
    loop = asyncio.get_running_loop()
    with tempfile.TemporaryDirectory(prefix="confonmr-sim-report-") as tmp, workspace() as lab, socket.socket() as sock:
        sock.bind((HOST, 0))
        monitor.port = port = sock.getsockname()[1]
        site, host = Site(lab), keypair()
        pin = site.pin(port, host, "known_hosts.report")
        app = DeliveryLab(Path(tmp), large=True, account=site.user)
        app.publish()
        export = app.export()
        # S02 has exactly one read-only outbound slot. Populate it on the server
        # with the approved block, never a private release or an arbitrary path.
        site.stage.rename(site.snapshot)
        lab.entries[site.snapshot] = lab.entries.pop(site.stage)
        site.activations.append(True)
        reads = []

        async def fetch(sftp, name, number):
            with site.snapshot.open("wb") as stream:
                stream.write(export.read(name, number))
            async with sftp.open("/snapshot", "rb") as remote:
                data = await remote.read()
            reads.append(dict(name=name, block=number, size=len(data)))
            return data

        async with site.serve(sock, host):
            for step in ("first", "resume"):
                async with client(port, str(pin), site.user, site.key) as conn:
                    async with conn.start_sftp_client() as sftp:
                        def receive(name, number):
                            return asyncio.run_coroutine_threadsafe(fetch(sftp, name, number), loop).result(10)

                        if step == "first":
                            with refuses(ConnectionError):
                                await asyncio.to_thread(app.retrieve, interrupt_after=1, transport=receive)
                            require(not app.ticket and len(reads) == 1, "Unexpected partial publication")
                        else:
                            resumed = await asyncio.to_thread(app.retrieve, transport=receive)
                            require(resumed["reused"] == reads[0]["size"], "Did not resume verified bytes")
                            before = len(reads)
                            app.scope = "none"
                            await asyncio.to_thread(app.retrieve, transport=receive)
                            require(len(reads) == before, "Unauthorized SFTP read")
        require(site.authenticated == [site.user, site.user], "Unexpected session identity")
        require(len(reads) == len({(r["name"], r["block"]) for r in reads}) and
                set(r["name"] for r in reads) == {"S/诊断报告.html", "S/model_shift_results.csv"},
                "Duplicate block or scope mismatch")
        app.online = False
        files = app.preview()["files"]
        key, = files
        require(len(app.download(key).content) == files[key]["size"], "Unusable offline report")
    return dict(reads=reads, reused=resumed["reused"], received=resumed["received"], unauthorized=0,
                cleanup=lab.removed, sessions=len(site.sessions), offline=True)


async def main():
    monitor = Boundary()
    sys.addaudithook(monitor)
    sys.audit("transport.check", monitor)
    async with asyncio.timeout(45):
        result = await exercise(monitor)
    sys.audit("transport.check", monitor)
    result["isolation"] = monitor.report()
    print(json.dumps(result, sort_keys=True))


asyncio.run(main())
