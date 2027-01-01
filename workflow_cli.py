"""CLI composition for the existing nmrflow.py entry. Publish after unlocking."""
import os
import subprocess
import sys

import nmrflow
import workflow_execution as execution


def _report(kind, *, refresh=True, **details):
    project = os.environ.get("NMR_PROJECT_DIR")
    if project:
        from project_views import event, refresh_from_env
        event(project, kind, **details)
        if refresh:
            refresh_from_env()


def _entry(args, path, cfg, batch, project_report):
    if args.action == "unlock":
        return execution._unlock(args, cfg)
    if args.action == "post":
        return execution.export(cfg, path.parent)
    automatic = project_report and not args.candidate
    # V6.2 can issue thousands of short xTB commands. Keep every event, but let
    # 02_status.sh and the PBS exit trap assemble the full file inventory.
    from functools import partial
    from v62_protocol import enabled
    report = partial(_report, refresh=False) if enabled(cfg) else _report
    results = execution.run_pbs(path, cfg, args.candidate, batch, event=report, automatic=automatic)
    if automatic:
        from project_console import automatic_post
        automatic_post(path.parent, cfg, path.parent / cfg["output"])
    return results


def main():
    return nmrflow.main(entry=_entry)


def launch():
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit("STOP: " + str(exc))
