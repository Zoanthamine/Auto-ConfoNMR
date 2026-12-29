"""B25 / S01. Verify all controls, then emit an offline simulation preview."""
from dataclasses import asdict
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    tests = Path(__file__).resolve().parent
    sys.path[:0] = [str(tests.parent), str(tests)]

from release_summary import project
from site_card import ACTIONS
from site_simulation import PROFILES, examples, open_lab, source_index


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def replay():
    history = source_index()
    controls = examples()
    cards = []
    for profile in PROFILES:
        with open_lab() as lab:
            run = lab.run(lab.request, profile)
        require(run["status"] == "observed" and not any(run["real"].values()), "Incomplete site observation")
        sim = run["simulation"]
        require(sim["calls"] == 2 and not any(n for k, n in sim.items() if k != "calls"), "Write detected")
        require(run["preview"] == dict(login="simulation/self", queues=["sim-cpu", "sim-view"],
                                       eligible=["sim-cpu"]), "Unexpected site scope")
        card = profile.card
        actions = {a: [card.policy(a), card.prototype(a)] for a in ACTIONS}
        counts = {k: run["real"][k] for k in ("connections", "qsub", "orca")}
        counts.update({k: sim[k] for k in ("calls", "accepted", "bytes")})
        summary = project(dict(version="5.0.0-rc2", environment="simulation", stage="query",
                               exit_code=0, error_class="none", counts=counts))
        cards.append(dict(**asdict(profile), actions=actions, measurement=run, summary=summary))
    for record in controls["refusals"].values():
        require(record["status"] == "refused" and not any(record["real"].values())
                and not any(record["simulation"].values()), "Isolation refusal lost")
    require(controls["monitor-off"]["status"] == "untested", "Missing observer")
    for key, record in controls["injected-audit-events"].items():
        counter = "pbs" if key == "qstat" else key
        require(record["status"] == "failed" and record["real"][counter] == 1, "Missed alarm")
    calibration = controls["calibration"]
    require(calibration["status"] == "observed" and not any(calibration["real"].values())
            and calibration["simulation"] == dict(calls=5, accepted=1, cancelled=1, processes=1,
                                                  bytes=4, qsub=1, orca=0, uploads=1, installs=0),
            "Missing counter control")
    return dict(version=1, environment="simulation", cards=cards, controls=controls,
                historical_ids=len(history), real_site="untested")


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("This harness accepts no options, paths or credentials.")
    print(json.dumps(replay(), ensure_ascii=False, indent=2, sort_keys=True))
