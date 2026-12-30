"""T23/T25/T44 tool fixtures. Replace only the consumed ledger transaction."""
from contextlib import nullcontext
from unittest.mock import patch

import managed_v5
import nmrflow
import pbs_scheduler
import pbs_receipts


def run_frozen(path, candidate, event, *, freeze_id):
    # These fixtures never claim to have received an actual ledger permit.
    permit = (path, candidate, event, freeze_id)
    with patch.object(managed_v5, "_authorized", return_value=nullcontext(permit)):
        return managed_v5._main()


def accept_batch(job, cfg, members):
    """Produce real serialized admission data from a synthetic qsub reply."""
    request = pbs_scheduler.plan(job.parent, cfg, list(members), 3, nmrflow.calculation_config(cfg))
    request.update(config_sha256=pbs_receipts.file_digest(job), batches=[])
    item = dict(events=[], tsv_count=0, tsv_prefix=pbs_receipts.digest([]))
    pbs_receipts.event(item, "unknown", "intent")
    pbs_receipts.event(item, "accepted", "fixture only", job="42.lab")
    request["batches"].append(item)
    pbs_receipts.persist(job.parent, [request])
