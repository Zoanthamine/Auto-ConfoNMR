"""A synthetic S04 publisher and subject-bound transfer, never a production endpoint."""
from dataclasses import asdict
from html import escape
import json
from pathlib import Path

import pbs_delivery
import pbs_release
from personal_site import check_parents, locked, write_record
from report_origin import encoded, fingerprint
import report_store
from runtime_files import _checked, _read_member


def snapshot(origin, results=None):
    rows = results or {cid: {"candidate": cid, "synthetic": True} for cid in origin.candidates}
    batch = dict(request=fingerprint(rows), number=1, candidates=list(origin.candidates),
                 job_id="1.pbs.test", state="accepted", queue_state="finished", exit_status=0,
                 results={cid: "success" for cid in rows},
                 artifacts={cid: fingerprint(row) for cid, row in rows.items()})
    return dict(site=origin.site, account=origin.account, project=origin.project,
                config_sha256=origin.config_sha256, batches=[batch], offline=False)


def render(stage, final, samples, *, large):
    reviewed = []
    for sample in samples:
        name = sample["sample"]
        folder = stage / name
        folder.mkdir()
        (folder / "model_shift_results.csv").write_bytes(
            b"synthetic,sample\n" + (b"true,S\n" * (95000 if large else 1)))
        (folder / "model_experiment.csv").write_bytes(b"synthetic,private\n")
        inputs = stage / ("_inputs_" + name)
        inputs.mkdir()
        (inputs / "only-private.bin").write_bytes(b"synthetic-private")
        html = (f'<!doctype html><meta charset="utf-8"><h1>模拟报告 · Simulation · {escape(name)}</h1>'
                '<p>合成数据，不含实算结果 · Synthetic data only</p>'
                '<a href="model_shift_results.csv">合成结果 · Results</a>'
                '<a href="model_experiment.csv">实验 · Experiment</a>')
        (folder / "诊断报告.html").write_text(html, encoding="utf8")
        reviewed.append(dict(sample=name, folder=name, report=name + "/诊断报告.html",
                             result=f"results/{final.name}/{name}", inputs=f"results/{final.name}/_inputs_{name}",
                             status="complete"))
    files = report_store.inventory(stage)
    batch = dict(run=final.name, status="complete", samples=reviewed)
    (stage / "batch.json").write_bytes(encoded(batch).encode())
    return reviewed, files


class DeliveryLab:
    def __init__(self, root, *, site="lab.invalid", account="pbs-user", project="demo",
                 candidates=("A", "B"), sample="S", scope="derived", workflow_sha256=None,
                 input_sha256=None, config_sha256=None, large=False, authorize=None):
        self.root = Path(root).absolute()
        check_parents(self.root)
        _checked(self.root, directory=True)
        self.remote = self.root / "endpoint"
        self.local = self.root / "desktop"
        for path in (self.remote, self.local):
            path.mkdir(mode=0o700, exist_ok=True)
            _checked(path, directory=True)
        self.origin = pbs_release.Origin(
            site, account, project, workflow_sha256 or fingerprint("workflow"), input_sha256 or fingerprint("input"),
            config_sha256 or fingerprint(list(candidates)), tuple(candidates), (sample,))
        self.sample = sample
        self.scope = scope
        self.approved = scope
        self.authorize = authorize
        self.large = large
        self.release = self.reader = self.ticket = None
        self.online = True
        self.bytes = 0
        self.transfers = []
        self.events = []
        self.receipt = self.root / "desktop-receipt.json"
        if self.receipt.exists():
            self.ticket = pbs_delivery.Ticket(**json.loads(_read_member(self.root, self.receipt.name)))
            if self.ticket.origin != self.origin.key:
                raise PermissionError("Wrong stored project")

    def publish(self, status=None, *, revision=1):
        origin = self.origin
        if not self.online:
            raise ConnectionError("Disconnected")
        if status is None:
            status = snapshot(origin)
        evidence = pbs_release.completed(origin, status)
        cfg = dict(candidates=[dict(id=cid) for cid in origin.candidates],
                   synthetic=True, project=origin.key, revision=revision)
        records = {cid: dict(manifest=fingerprint(row), artifacts=row["artifacts"],
                             input_sha256=origin.input_sha256) for cid, row in evidence.items()}
        inputs = dict(schema=1, authority="pbs", candidates=records, config=cfg, freeze_id=None,
                      samples=[dict(sample=self.sample)], synthetic=True, scientific=False,
                      workflow=origin.workflow_sha256)
        expected_inputs = fingerprint(inputs)
        parameters = fingerprint(cfg)
        with locked(self.remote / "publish.lock"):
            report_store.publish(self.remote, lambda: inputs,
                                 lambda *args: render(*args, large=self.large))
            self.callback = dict(origin=origin.key, execution=fingerprint(evidence), status="complete",
                                 **json.loads(_read_member(self.remote / "results", "latest.json")))
            self.parameters = parameters
            self.expected_inputs = expected_inputs
            self.release = pbs_release.register(self.remote, origin, status, parameters_sha256=self.parameters,
                                                expected_inputs_sha256=expected_inputs,
                                                callback=self.callback)
        self.events.append(dict(action="publish", version=self.release.version))
        return self.status()

    def export(self):
        if not self.release:
            raise ValueError("No registered report")

        def authorize(release, scope):
            return (self.online and release == self.release and release.origin == self.origin and
                    self.scope == scope and scope in ("derived", "full") and
                    self.approved in (scope, "full") and
                    (self.authorize is None or self.authorize() is True))

        return pbs_release.Export(self.remote, self.release, self.scope, authorize=authorize)

    def retrieve(self, *, interrupt_after=None, transport=None):
        if self.scope == "none":
            return self.status()
        source = self.export()
        receive = transport or source.read
        count = 0

        def read(name, number):
            nonlocal count
            if count == interrupt_after:
                raise ConnectionError("Interrupted simulated report transfer")
            data = receive(name, number)
            count += 1
            self.events.append(dict(action="download", name=name, block=number, size=len(data)))
            self.bytes += len(data)
            return data

        source.read = read
        self.ticket, stats = pbs_delivery.retrieve(self.local, source, self.release, self.scope,
                                                  previous=self.ticket)
        write_record(self.receipt, asdict(self.ticket))
        self.transfers.append(stats)
        self.reader = None
        return self.status()

    def preview(self):
        if not self.ticket:
            raise ValueError("No local report")
        self.reader = pbs_delivery.OfflineReport(self.local, self.ticket, self.origin, self.sample)
        return self.reader.preview()

    def download(self, key):
        if not self.reader or self.origin.key != self.ticket.origin:
            raise PermissionError("Open this registered report first")
        return self.reader.download(key)

    def status(self):
        stats = self.transfers[-1] if self.transfers else {}
        return dict(authority="pbs", synthetic=True, scientific=False, scope=self.scope,
                    remote_version=self.release.version if self.release else None,
                    local_version=self.ticket.version if self.ticket else None,
                    report="ready" if self.release else "pending",
                    delivery="on-site" if self.scope == "none" else "local" if self.ticket else "pending",
                    bytes=self.bytes, received=stats.get("received", 0), reused=stats.get("reused", 0),
                    excluded=stats.get("excluded"))
