"""Opt-in, single-user desktop host for the Studio project wizard."""
import argparse
from functools import partial
import json
from pathlib import Path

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
        if not isinstance(item, dict) or item.keys() not in ({"limits", "request"}, {"limits", "request", "wsl"}):
            raise ValueError("Use limits, request and optionally wsl")
        if "wsl" in item:
            from wsl_channel import Channel, Target
            wsl = item["wsl"]
            if not isinstance(wsl, dict) or wsl.keys() != {"target", "output", "storage"}:
                raise ValueError("Expected a confirmed WSL target, output and storage budget")
            channel = Channel(Target(**wsl["target"]), Path(wsl["output"]), wsl["storage"], start=False)
            sites[key] = Site(None, item["limits"], item["request"], channel=channel)
        else:
            sites[key] = Site(partial(personal_site.load_site, key), item["limits"], item["request"])
    return Projects(state, sites)


def connect(page, server, owner):
    """Only a fresh isolated page under the control of this host may receive the session."""
    url = server.url + "/wizard"
    response = page.goto(url)
    if response is None or response.status != 200 or page.url != url:
        raise RuntimeError("Cannot open the local wizard")
    page.evaluate("([url, token]) => { if (location.href === url) return window.openProjectWizard(token) }",
                  [url, server.control.issue(owner)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=Path, required=True, help="Trusted site catalogue JSON")
    parser.add_argument("--state", type=Path, required=True, help="Existing private directory for this user")
    args = parser.parse_args()
    projects = profiles(args.state, args.profiles)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=False)
        server, thread, _ = start_server(local_control=True)
        try:
            server.control.enable_projects("desktop", projects)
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
