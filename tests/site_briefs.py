"""Reviewed B25 input, kept outside the runtime inventory. No user config."""
from site_card import SiteCard


def first_site() -> SiteCard:
    return SiteCard(
        version=1, environment="simulation", entry="lab.invalid",
        auth="ephemeral", fingerprint_source="test-register", scheduler="pbs-sim-v1",
        billing="test-budget", visible_queues=("sim-cpu", "sim-view"), usable_queues=("sim-cpu",),
        cores=8, memory_gib=32, minutes=60, jobs_per_hour=2, shared=True,
        software=("python", "crest", "xtb", "orca"), node="matching",
        install="personal", egress="summary", grants=("connect", "query", "report", "retrieve"),
    )
