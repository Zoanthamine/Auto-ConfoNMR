"""One disposable subprocess. Emits business facts, never credentials or generated host paths."""
import json
from pathlib import Path
import sys


def run(mode):
    from simlab import nodes, queue, release
    import site_simulation
    row = {"isolation": site_simulation.examples(), "queue": queue.replay(),
           "nodes": nodes.replay(), "release": release.replay()}
    if mode in ('endpoint', 'full'):
        from simlab import transport
        row["transport"] = transport.replay()
    if mode == 'full':
        from simlab import batches
        row["product"] = batches.replay()
    return row


if __name__ == "__main__":
    if (not __debug__ or not sys.flags.isolated or not sys.flags.no_site or len(sys.argv) != 3
            or sys.argv[1] not in ('commands', 'endpoint', 'full')):
        raise SystemExit("Use tests/run_simulation.py")
    path = Path(__file__).resolve()
    sys.path[:0] = [str(path.parents[1]), str(path.parents[2])]
    if sys.argv[1] != 'commands':
        sys.path.append(sys.argv[2])
    print(json.dumps(run(sys.argv[1]), ensure_ascii=False, allow_nan=False))
