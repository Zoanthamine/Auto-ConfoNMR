"""Opt-in, single-user desktop host for the Studio project wizard."""
import argparse
from functools import partial
import json
from pathlib import Path
import sys

import personal_site
from studio_projects import Projects, Site
from web_studio import start_server


def profiles(state, config):
    """Use only an administrator/user supplied catalogue, separate from Studio exports."""
    data = json.loads(config.read_text(encoding="utf-8-sig"), object_pairs_hook=personal_site._unique_fields)
    if not isinstance(data, dict) or not data:
        raise ValueError("Expected a non-empty site catalogue")
    sites = {}
    for key, item in data.items():
        personal_site._check_id(key)
        if not isinstance(item, dict) or not {"limits", "request"} <= item.keys() <= {
                "limits", "request", "wsl", "ensembles"}:
            raise ValueError("Use limits, request and optionally wsl and ensembles")
        ensembles = item.get("ensembles", {})
        if "wsl" in item:
            from wsl_channel import Channel, Target
            wsl = item["wsl"]
            if not isinstance(wsl, dict) or wsl.keys() != {"target", "output", "storage"}:
                raise ValueError("Expected a confirmed WSL target, output and storage budget")
            channel = Channel(Target(**wsl["target"]), Path(wsl["output"]), wsl["storage"], start=False)
            sites[key] = Site(None, item["limits"], item["request"], channel=channel, ensembles=ensembles)
        else:
            sites[key] = Site(partial(personal_site.load_site, key), item["limits"], item["request"],
                              ensembles=ensembles)
    return Projects(state, sites)


def engines(projects, policy, *, trusted_worker=None):
    """Storage estimates are part of a separate trusted host policy, never the bundle."""
    from studio_engine import Engine
    data = json.loads(policy.read_text(encoding="utf-8-sig"), object_pairs_hook=personal_site._unique_fields)
    if not isinstance(data, dict) or not data or not data.keys() <= projects.sites.keys():
        raise ValueError("Use only confirmed site IDs")
    result = {}
    for name, costs in data.items():
        site = projects.sites[name]
        if (not isinstance(costs, dict) or costs.keys() != {"output_bytes", "scratch_bytes"}
                or not all(type(n) is int and 0 < n < 2**63 for n in costs.values())):
            raise ValueError("Expected two positive per-candidate storage estimates")
        if site.backend not in ("local", "wsl"):
            raise ValueError("Expected a managed site")
        if site.backend == "local" and sys.platform != "linux":
            raise ValueError("Native execution requires Linux")
        if site.backend == "local" and trusted_worker is not None:
            from managed_host import launch
            from managed_linux import native
            port = native(site.load, launch=partial(launch, trusted_worker=trusted_worker))
        else:
            port = site.jobs()
        result[name] = lambda record, s=site, c=costs, p=port: Engine(
            s, record["project_id"], record["freeze_id"], port=p, **c)
    return result


def connect(page, server, owner, target="local", *, identify=None):
    """Only the exact top-level wizard gets this in-memory, revocable desktop session."""
    from studio_environment import discover

    if target not in ("local", "pbs"):
        target = "local"
    url = server.url + "/wizard"
    response = page.goto(url)
    if response is None or response.status != 200 or page.url != url:
        raise RuntimeError("Cannot open the local wizard")
    grant = None

    def release(*_):
        nonlocal grant
        if grant is not None:
            server.control.revoke(grant)
            grant = None

    def deliver(*_):
        nonlocal grant
        release()
        if page.url != url or (identify is not None and identify() != owner):
            return
        grant = server.control.issue(owner, environment=partial(discover, target=target))
        try:
            page.evaluate("([url, token]) => { if (location.href === url && self === top)"
                          " return window.openProjectWizard(token, true) }", [url, grant])
        except Exception:
            release()
            if not page.is_closed():
                raise

    page.on("close", release)
    page.on("framenavigated", lambda frame: release() if frame == page.main_frame else None)
    page.on("load", deliver)
    deliver()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=Path, required=True, help="Trusted site catalogue JSON")
    parser.add_argument("--state", type=Path, required=True, help="Existing private directory for this user")
    parser.add_argument("--run-policy", type=Path, help="Trusted Linux/WSL site storage estimates for job control")
    parser.add_argument("--allow-submit", action="store_true", help="Enable explicit admission and retry")
    parser.add_argument("--allow-publish", action="store_true", help="Enable explicit report publication")
    args = parser.parse_args()
    if (args.allow_submit or args.allow_publish) and not args.run_policy:
        parser.error("Job actions require --run-policy")
    projects = profiles(args.state, args.profiles)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=False)
        server, thread, _ = start_server(local_control=True)
        try:
            server.control.enable_projects("desktop", projects)
            server.control.enable_runs("desktop", engines(projects, args.run_policy) if args.run_policy else {},
                                       submit=args.allow_submit, publish=args.allow_publish)
            page = browser.new_page(service_workers="block")
            connect(page, server, "desktop")
            page.wait_for_event("close", timeout=0)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
            browser.close()


if __name__ == "__main__":
    main()
