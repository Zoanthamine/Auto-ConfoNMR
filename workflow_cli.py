"""CLI composition for the existing nmrflow.py entry. Publish after unlocking."""
import os
import subprocess
import sys

import nmrflow
import workflow_execution as execution


def _report(kind, **details):
    project = os.environ.get("NMR_PROJECT_DIR")
    if project:
        from project_views import event, refresh_from_env
        event(project, kind, **details)
        refresh_from_env()


def _entry(args, path, cfg, batch, project_report):
    if args.action == "unlock":
        return execution._unlock(args, cfg)
    if args.action == "post":
        return execution.export(cfg, path.parent)
    automatic = project_report and not args.candidate
    results = execution.run_pbs(path, cfg, args.candidate, batch, event=_report, automatic=automatic)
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
