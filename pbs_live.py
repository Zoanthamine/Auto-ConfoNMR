"""Opt-in PBS project wizard for a registered site. No unattended submission."""
import argparse
import base64
from pathlib import Path
import sys
from time import monotonic

import desktop_host
from pbs_live_contract import ProjectSession
from pbs_live_panel import project_panel
from pbs_live_ssh import exchange
from pbs_material import MAX_IMPORT, describe
from pbs_ssh import Profile


def session(profile):
    return ProjectSession(profile.registration(), lambda: int(monotonic()),
                          lambda action, **request: exchange(profile, action, **request))


# A private closure, not a writable window.choice or a Python binding. A file
# and the acknowledgement can only come from the current offline document.
_LISTEN = """limit => {
    let pending = null, checked = false
    const main = document.querySelector('main')
    const revision = Number(main.dataset.revision)
    const field = id => document.getElementById(id)
    const mode = field('mode')
    if (mode && field('v62Dft')) {
        const coreChoice = field('v62Cores'), custom = field('v62CustomCores')
        const preset = field('preset'), preview = main.querySelector('[data-action=preview]')
        const structure = field('structure'), planError = field('planError')
        const inputs = ['candidate','mode','v62Solvent','v62Dft','v62Cores','v62CustomCores','preset'].map(field)
        const options = Array.from(preset.options)
        const approved = (o, n) => o.dataset.v62Ok==='1' && Number(o.dataset.cores)===n
        const allowed = (select, value) => Array.from(select.options).some(o => o.value===value)
        let requested = null, previous = null, standardPreset = preset.value
        let manual = null, reading = false, unapproved = false
        const setCores = n => {
            coreChoice.value = n===8 || n===16 ? String(n) : 'custom'
            custom.value = coreChoice.value==='custom' ? String(n) : ''
        }
        setCores(8)
        const sync = () => {
            const advanced = ['v62','v62_polyol'].includes(mode.value)
            main.querySelectorAll('[data-v62]').forEach(x => x.hidden = !advanced)
            field('v62Solvent').disabled = field('v62Dft').disabled = !advanced
            const isCustom = advanced && coreChoice.value === 'custom'
            field('customCoreField').hidden = custom.disabled = !isCustom
            coreChoice.disabled = !advanced
            const value = isCustom ? custom.value : coreChoice.value
            const cores = /^[1-9][0-9]{0,6}$/.test(value) && Number(value)>=2 && Number(value)<=1000000 ? Number(value) : 0
            if (advanced && previous===false) standardPreset = preset.value
            for (const o of options) {
                const usable = !advanced || approved(o,cores)
                o.disabled = o.hidden = !usable
            }
            if (!advanced && previous===true) preset.value = standardPreset
            if (!preset.selectedOptions.length || preset.selectedOptions[0].disabled)
                preset.value = options.find(o => !o.disabled)?.value ?? ''
            const blocked = unapproved || (advanced && !preset.value) ||
                (requested!==null && (!advanced || requested!==cores))
            field('coreWarning').hidden = !blocked
            preview.disabled = reading || !planError.hidden || blocked
            previous = advanced
        }
        mode.onchange = coreChoice.onchange = custom.oninput = sync
        sync()
        structure.onchange = structure.oncancel = async event => {
            if (pending) return
            if (event.type==='cancel') structure.value = ''
            // Restore the exact allocation, not just its core count. Several can match.
            if (manual) {
                inputs.forEach((input, i) => input.value = manual.values[i])
                standardPreset = manual.standardPreset
                previous = manual.previous
                manual = null
            }
            requested = null
            unapproved = false
            planError.hidden = true
            const file = structure.files[0]
            reading = Boolean(file && file.name.toLowerCase().endsWith('.json'))
            sync()
            if (!reading) return
            let plan
            try {
                if (file.size<=Math.min(limit,262144)) plan = JSON.parse(await file.text())
            } catch { /* Report invalid or unreadable JSON before preview. */ }
            if (pending || file!==structure.files[0] || !main.isConnected) return
            reading = false
            const explicit = plan?.format==='AutoConfoNMR-PBS-V6.2-2'
            // The host still checks the full file and equality with the reviewed choices.
            if ((!explicit && plan?.format!=='AutoConfoNMR-PBS-V6.2-1') ||
                typeof plan.candidate!=='string' || !/^[A-Za-z][A-Za-z0-9_]{0,23}$/.test(plan.candidate) ||
                /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(plan.candidate) ||
                typeof plan.sdf!=='string' || !plan.sdf || Object.keys(plan).length!==(explicit?7:6) ||
                !['v62','v62_polyol'].includes(plan.mode) || !allowed(mode,plan.mode) ||
                !allowed(field('v62Solvent'),plan.solvent) || !Number.isInteger(plan.n_dft) ||
                plan.n_dft<1 || plan.n_dft>Number(field('v62Dft').max) ||
                (explicit && (!Number.isInteger(plan.cores) || plan.cores<2 || plan.cores>1000000))) {
                planError.hidden = false
                sync()
                return
            }
            if (explicit && !options.some(o => approved(o,plan.cores))) {
                unapproved = true
                sync()
                return
            }
            manual = {values:inputs.map(input => input.value), standardPreset, previous}
            field('candidate').value = plan.candidate
            mode.value = plan.mode
            field('v62Solvent').value = plan.solvent
            field('v62Dft').value = plan.n_dft
            requested = explicit ? plan.cores : null
            setCores(requested ?? 8)
            sync()
        }
    }
    const approve = field('approve')
    const submit = main.querySelector('[data-action=submit]')
    // A synthetic click can still produce a trusted downstream change event.
    if (approve) approve.onclick = event => {
        if (!event.isTrusted) event.preventDefault()
        checked = event.isTrusted && approve.checked
        submit.disabled = !checked
    }
    document.onclick = event => {
        const b = event.target.closest('button[data-action]')
        if (!event.isTrusted || !b || !main.contains(b) || b.disabled || pending) return
        const action = b.dataset.action
        const item = {action, revision}
        if (action === 'preview') {
            if (!document.querySelector('form').reportValidity()) return
            const file = field('structure').files[0]
            if (file && file.size <= limit && file.size > 0) {
                item.file = file
                item.candidate = field('candidate').value
                item.mode = field('mode').value
                item.preset = Number(field('preset').value)
                if (['v62','v62_polyol'].includes(item.mode)) {
                    const selected = field('v62Cores').value
                    item.cores = Number(selected==='custom' ? field('v62CustomCores').value : selected)
                    item.solvent = field('v62Solvent').value
                    item.n_dft = field('v62Dft').valueAsNumber
                }
            }
        }
        if (action === 'submit') {
            if (!checked || !approve.checked) return
            checked = false
            item.confirmed = true
        }
        pending = item
        main.querySelectorAll('button,input,select').forEach(el => el.disabled = true)
    }
    return {take: async reportsClosed => {
        const item = pending
        if (!item) {
            // Keep this listener alive across close. Even a click arriving just
            // after the poll must survive until the next tick.
            if (reportsClosed) {
                main.querySelector('[data-report-notice]')?.remove()
                main.querySelectorAll('[data-action=status],[data-action=reports]')
                    .forEach(b => b.disabled = false)
            }
            return null
        }
        if (item.file) {
            const reader = new FileReader()
            item.content = await new Promise(resolve => {
                reader.onload = () => resolve(reader.result.split(',')[1])
                reader.onerror = () => resolve('')
                reader.readAsDataURL(item.file)
            })
            delete item.file
        }
        return item
    }}
}"""


class ProjectPanel:
    def __init__(self, make_model, reports=None, *, site_tag=None):
        self.site_tag = site_tag
        self.make_model = make_model
        self.reports = reports
        self.child = None
        self.window = self.model = self.listener = None

    def close(self):
        if self.child:
            self.child.close()
            self.child = None
        if self.model:
            view = self.model.view()
            self.model.act("logout", view["revision"])
        self.window = self.model = self.listener = None

    def bind(self, window, guard):
        self.close()
        guard()
        self.window, self.guard = window, guard
        self.model = self.make_model()
        self.english = False
        self._render()

    def _render(self, *, failure=None, busy=False):
        self.guard()
        state = self.model.view()
        state["site_tag"] = self.site_tag or ""
        state["reports"] = self.reports is not None
        state["reports_open"] = self.child is not None
        self.revision = state["revision"]
        if self.listener is not None:
            self.listener.dispose()
            self.listener = None
        self.window.set_content(project_panel(state, english=self.english, failure=failure, busy=busy))
        if not busy:
            self.listener = self.window.evaluate_handle(_LISTEN, MAX_IMPORT)

    def _process(self, item):
        action, revision = item["action"], item["revision"]
        if type(revision) is not int or revision != self.revision:
            raise PermissionError("Stale project view")
        if action == "language":
            self.english = not self.english
            self._render()
            return
        if self.child and action in ("status", "reports"):
            self._render()
            return
        if action == "reports" and self.reports:
            state = self.model.view()
            if state["step"] not in ("offline", "complete", "missing") or revision != state["revision"]:
                raise PermissionError
            proof = self.model.frozen_proof
            if state["step"] != "offline" and not proof:
                raise PermissionError
            # The factory is synchronous. A failed child must not close its
            # parent or leave an unowned blank page in this isolated context.
            existing = set(self.window.context.pages)
            try:
                self.child = self.reports(self.window, self.guard, proof, self.english)
            except Exception:
                for page in self.window.context.pages:
                    if page not in existing and not page.is_closed():
                        page.close()
                self.guard()  # Identity failures still terminate the session.
                self._render(failure="reports")
                return
            self._render()
            return
        if self.child:
            self.child.close()
            self.child = None
        kwargs = {}
        self._render(busy=True)
        if action == "preview":
            try:
                raw = base64.b64decode(item["content"], validate=True)
                spec, data = describe(raw, item["candidate"], item["mode"], item["preset"],
                                      solvent=item.get("solvent"), n_dft=item.get("n_dft"),
                                      cores=item.get("cores", 8))
                kwargs.update(spec=spec, data=data)
            except Exception:
                self._render(failure="file")
                return
        elif action == "submit":
            kwargs["confirmed"] = item.get("confirmed") is True
        try:
            self.model.act(action, revision, guard=self.guard, **kwargs)
        except (ValueError, PermissionError):
            self._render(failure=action)
            return
        self._render()

    def tick(self):
        if not self.window:
            return
        if self.window.is_closed():
            self.close()
            return
        try:
            self.guard()
            if self.model.view()["revision"] != self.revision:
                if self.child:
                    self.child.close()
                    self.child = None
                self._render()
                return
            reports_closed = False
            if self.child:
                if not self.child.page.is_closed():
                    self.child.tick()
                if self.child.page.is_closed():
                    self.child.close()
                    self.child = None
                    reports_closed = True
            item = self.listener.evaluate("(listener, closed) => listener.take(closed)", reports_closed)
            if item is not None:
                self.guard()
                self._process(item)
        except Exception:
            window = self.window
            self.close()
            if not window.is_closed():
                window.close()


def gui(profile):
    from pbs_reports import Reports, local_library

    def reports(window, guard, proof, english):
        library = local_library()
        return Reports(window.context.new_page(), guard, library,
                       lambda action, **kw: exchange(profile, action, **kw), proof, english)

    panel = ProjectPanel(lambda: session(profile), reports, site_tag=profile.site_tag())
    try:
        with desktop_host.session(Path.home() / "Downloads/Auto-ConfoNMR",
                                  remote_panel=panel.bind) as (page, windows, browser):
            while browser.is_connected() and not page.is_closed():
                panel.tick()
                if not page.is_closed():
                    page.wait_for_timeout(200)
    finally:
        panel.close()


def choose_site():
    """One native selection per trusted launch. No registration in the page or command line."""
    import local_port
    try:
        owner = desktop_host.identity()
        path = local_port.choose_archive(registration=True)
        if path is None:
            return 0
        if (desktop_host.identity() != owner or path.suffix.lower() != ".json"
                or not path.is_absolute() or path.is_symlink() or not path.is_file()
                or path.resolve(strict=True) != path):
            raise ValueError("Expected a private registration")
        with path.open("rb") as stream:
            profile = Profile.load(stream.read(8193))
        gui(profile)
    except Exception:
        local_port.registration_error()
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", required=True, help="Private desktop registration, or - for stdin")
    args = parser.parse_args()
    try:
        desktop_host.identity()
        if args.registration == "-":
            raw = sys.stdin.buffer.read(8193)
        else:
            with Path(args.registration).open("rb") as stream:
                raw = stream.read(8193)
        gui(Profile.load(raw))
    except Exception:
        print("PBS project session stopped. Check private registration and desktop dependencies.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
