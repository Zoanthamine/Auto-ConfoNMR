"""A02 / G03. Rebuild disposable records, then export a deterministic comparison."""
import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    tests = Path(__file__).resolve().parent
    sys.path[:0] = [str(tests.parent), str(tests)]

from task_host import bind_memory
from task_query_cases import NOW, REQUEST, ATTEMPT, BATCH, fixture, multi_batch
from task_query_observer import observe


def replay(output, inject=None):
    artifacts = {}
    ref = None
    with fixture() as cases:
        for source in ("memory", "native", "multi"):
            with observe(cases) as counts:
                if source == "multi":
                    cap, request, reader = multi_batch()
                    host = bind_memory(cap, reader, clock=lambda: NOW)
                else:
                    request = REQUEST
                    host = cases.host(source)
                if source == "memory" and inject == "identity":
                    cases.memory.reply["subject"] = "other"
                if source == "memory" and inject == "write":
                    (cases.root / "unexpected").write_text("mistake")
                view = host.query(request)
                page = host.page(view)
            if source == "multi":
                if view.status != "unknown" or [b.status for b in view.batches] != [
                        "recorded", "unconfirmed", "unsent"]:
                    raise AssertionError("Mixed receipts lost their separate states")
            else:
                if (view.status != "available" or view.source != source or view.request != REQUEST
                        or len(view.batches) != 1 or view.batches[0].batch != BATCH
                        or len(view.batches[0].attempts) != 1 or view.batches[0].attempts[0].attempt != ATTEMPT
                        or counts["readonly_connections"] != int(source == "native")):
                    raise AssertionError(f"Unconfirmed identity or receipt: {source} {view.status}")
                normalized = replace(view, source="memory")
                if ref is not None and normalized != ref:
                    raise AssertionError("Different projections for the same request")
                ref = normalized
            if any(module.startswith("wsl_") for module in sys.modules):
                raise AssertionError("Unexpected WSL dependency")
            artifacts[source + ".html"] = page
            artifacts[source + ".json"] = json.dumps(
                dict(protocol=1, fixture="synthetic", observed_at=NOW.isoformat(), view=asdict(view),
                     counters=counts), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            print(source, view.status, "SQL(ro)", counts["readonly_connections"],
                  "rows", counts["after"], "side effects 0")
    output.mkdir(parents=True, exist_ok=False)
    for name, text in artifacts.items():
        with (output / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new evidence directory")
    parser.add_argument("--inject", choices=("write", "identity"), help="Negative control, expected to fail")
    args = parser.parse_args()
    replay(args.output, args.inject)
