"""B38 assembly. Only the test host can reach the disposable simulation."""
from contextlib import ExitStack
from pathlib import Path
import tempfile

from pbs_project import Upload
from pbs_wizard import Wizard
from .delivery_flow import DeliveryLab
from .job_port import open_jobs
from .project_flow import private_site, upload
from .site_wizard import PrivateStore, SiteWizard, inventory


class Simulation(ExitStack):
    def __init__(self, *, lost=False, interrupt=False, scope="derived", missing=False, payload=None):
        super().__init__()
        self.root = Path(self.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.op = upload(self.root) if payload is None else Upload(private_site(self.root), payload)
        self.site = SiteWizard(project=self.op.project.name)
        prepare = None
        if missing:
            from test_pbs_site_wizard import package
            self.site.tools = inventory("missing-dependency")
            self.site.compute = inventory("missing-dependency")
            self.site.private_store = PrivateStore()
            self.callback(self.site.private_store.temp.cleanup)
            pkg, data = package("crest")

            def prepare(mode, confirmation=None):
                return self.site.prepare(mode, confirmation=confirmation, packages={"crest": pkg},
                                         payloads={"crest": data})
        self.lost, self.interrupt = lost, interrupt
        self.wizard = Wizard(self.site, self.op, self.jobs_for, self.report_for, scope=scope, prepare=prepare)
        self.nodes = []
        self.node_failed = False
        self.queue = self.lab = None
        self.events = []

    def jobs_for(self, op, site, resources, batch_size):
        self.jobs, self.queue = self.enter_context(open_jobs(
            op.project, verify=op.verify, authorize=site.authorize, resources=resources,
            batch_size=batch_size, queue=resources["queue"]))
        if self.lost:
            self.queue.inject(2, "lost")
        return self.jobs

    def report_for(self, receipt, candidates, scope):
        self.lab = DeliveryLab(self.root, project=receipt["project"], candidates=tuple(candidates),
                               workflow_sha256=receipt["workflow_sha256"], input_sha256=receipt["input"],
                               config_sha256=receipt["config_sha256"], scope=scope, large=True,
                               authorize=lambda: self.site.authorize(
                                   "transfer", receipt["request"])["request"] == receipt["request"])
        if self.interrupt:
            original = self.lab.retrieve
            def interrupted():
                self.lab.retrieve = original
                return original(interrupt_after=1)
            self.lab.retrieve = interrupted
        return self.lab

    def complete(self):
        if self.wizard.view()["step"] != "refresh" or self.node_failed:
            raise PermissionError("Wait for a confirmed batch")
        self.site.authorize("status", self.op.request)
        # A failed node check invalidates this run. Further clicks must not
        # advance the scheduler clock past the failure and invent success.
        self.node_failed = True
        self.queue.advance(1)
        # Preserve cancellation evidence before S03 expires it. Only running
        # jobs have a node allocation to verify.
        verified = []
        for row in self.queue.accepted():
            reply = self.queue.qstat(row["job_id"])
            if reply.returncode or reply.stderr or not reply.stdout.startswith("Job Id: " + row["job_id"] + "\n"):
                raise PermissionError("Unverified queue response")
            if "job_state = R\n" in reply.stdout:
                verified.append(self.site.node(row["job_id"]))
            elif "exit_status = 271\n" not in reply.stdout:
                raise PermissionError("Allocation cannot be verified")
        self.jobs.port.finish()
        self.nodes.extend(verified)
        self.queue.advance(2)
        self.jobs.port.finish()
        self.node_failed = False

    def step(self, action, **kwargs):
        prior = self.wizard.view()
        view = self.wizard.act(action, prior["revision"], **kwargs)
        self.events.append(dict(action=action, **self.wizard.support(),
                                admissions=len(self.queue.accepted()) if self.queue else 0))
        return view
