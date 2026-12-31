"""Opt-in, check-only host for the desktop's isolated remote_panel extension."""
import argparse
import json
from pathlib import Path
import sys
from time import monotonic

import desktop_host
from pbs_inspection import Inspection, MODES
from pbs_panel import inspection_panel
from pbs_ssh import Profile, ReadChannel, inspect_site


def inspector(profile):
    reg = profile.registration()
    def clock():
        return int(monotonic())
    def open_channel():
        return ReadChannel(lambda mode:inspect_site(profile,mode),reg,clock()+300)
    return Inspection(reg,clock,open_channel)


class ReadOnlyPanel:
    """The page has no Python binding. Poll only its fixed, revisioned decisions."""
    def __init__(self, make_model, site_tag=None):
        self.site_tag = site_tag
        self.make_model = make_model
        self.window = self.model = None

    def close(self):
        if self.model:
            self.model.close()
        self.window = self.model = None

    def bind(self, window, guard):
        self.close()
        guard()
        self.window, self.guard = window,guard
        self.model = self.make_model()
        self.english = False
        self._render()

    def _render(self, *, failure=False, busy=False):
        self.guard()
        state = self.model.view()
        state["site_tag"] = self.site_tag
        self._revision = state["revision"]
        self.window.set_content(inspection_panel(state,english=self.english,failure=failure,busy=busy))
        self.window.evaluate("""() => {
            window.choice = null
            document.onclick = e => {
                const b = e.target.closest('button[data-action]')
                if (!e.isTrusted || !b || b.disabled || window.choice) return
                window.choice = [b.dataset.action, Number(document.querySelector('main').dataset.revision)]
            }
        }""")

    def tick(self):
        if not self.window:
            return
        if self.window.is_closed():
            self.close()
            return
        try:
            self.guard()
            if self.model.view()["revision"] != self._revision:
                self._render()
                return
            decision = self.window.evaluate("window.choice")
            if decision is None:
                return
            if (not isinstance(decision,list) or len(decision)!=2 or type(decision[0]) is not str
                    or type(decision[1]) is not int or decision[1] != self._revision):
                raise PermissionError("Stale desktop decision")
            action, revision = decision
            if action == "language":
                self.english = not self.english
            else:
                self._render(busy=True)
                try:
                    self.model.act(action,revision,guard=self.guard)
                except (ValueError,PermissionError):
                    self.model.close()
                    self._render(failure=True)
                    return
            self._render()
        except Exception:
            win = self.window
            self.close()
            if not win.is_closed():
                win.close()


def gui(profile):
    host = ReadOnlyPanel(lambda: inspector(profile), profile.site_tag())
    try:
        with desktop_host.session(Path.home()/"Downloads"/"Auto-ConfoNMR",
                                  remote_panel=host.bind) as (page,windows,browser):
            while browser.is_connected() and not page.is_closed():
                host.tick()
                if not page.is_closed():
                    page.wait_for_timeout(200)
    finally:
        host.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration",required=True,help="Private desktop registration file, or - for stdin")
    parser.add_argument("--check",choices=MODES,help="Only output the sanitized inspection, without the GUI")
    args = parser.parse_args()
    try:
        desktop_host.identity()
        if args.registration == "-":
            raw=sys.stdin.buffer.read(8193)
        else:
            with Path(args.registration).open("rb") as stream:
                raw=stream.read(8193)
        profile=Profile.load(raw)
        if args.check:
            model=inspector(profile)
            try:
                model.act("connect",0)
                view=model.act(args.check,1)
                print(json.dumps(view["facts"],sort_keys=True))
            finally:
                model.close()
        else:
            gui(profile)
    except Exception:
        print("PBS read-only inspection stopped. Check the private registration, desktop dependencies, "
              "host key, login identity and PBS client.",file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
