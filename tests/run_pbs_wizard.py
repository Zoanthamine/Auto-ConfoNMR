"""B38 opt-in graphical simulator. No HTTP server, production binding or imported code."""
import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright
from pbs_panel import panel
from simlab.wizard_flow import Simulation


class Desktop:
    def __init__(self, page, sim):
        self.page, self.sim = page, sim
        self.english = False
        self.report = None
        self.stopped = False
        self.failures = []
        self.requests = []
        page.on("pageerror", lambda error: self.failures.append(str(error)))
        page.on("request", lambda req: self.requests.append(req.url))
        page.context.route("**/*", lambda route: route.abort())
        self.render()

    def render(self):
        self.page.set_content(panel(self.sim.wizard.view(), english=self.english,
                                    report=self.report, failure=self.stopped))
        # Top document only. A sandboxed report has neither a handler nor a bridge.
        self.page.evaluate("""() => {
            window.choice = null
            document.onclick = e => {
                const b = e.target.closest('button[data-action]')
                if (!b || window.choice) return
                window.choice = [b.dataset.action, b.dataset.index, document.querySelector('main').dataset.revision]
            }
        }""")

    def receive(self, timeout=8000):
        action, index, revision = self.page.wait_for_function("window.choice", timeout=timeout).json_value()
        if int(revision) != self.sim.wizard.view()["revision"]:
            raise ValueError("Expired desktop view")
        self.stopped = False
        if action == "language":
            self.english = not self.english
        elif action == "local":
            self.report = self.sim.wizard.offline()
        else:
            if action == "refresh" and not self.sim.nodes:
                self.sim.complete()
            with redirect_stdout(io.StringIO()):
                self.sim.step(action, index=int(index) if index is not None else None)
        self.render()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=["normal", "recovery", "restricted"], default="recovery")
    args = parser.parse_args()
    interrupted = args.case == "recovery"
    scope = "none" if args.case == "restricted" else "derived"
    with Simulation(lost=interrupted, interrupt=interrupted, scope=scope) as sim, sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page(viewport={"width": 1100, "height": 850})
        desktop = Desktop(page, sim)
        try:
            while not page.is_closed():
                try:
                    desktop.receive(timeout=0)
                except (PermissionError, ValueError, ConnectionError):
                    desktop.stopped = True
                    desktop.render()
                except Exception:
                    if not page.is_closed():
                        raise
        finally:
            print(json.dumps(sim.wizard.support()))
            browser.close()


if __name__ == "__main__":
    main()
