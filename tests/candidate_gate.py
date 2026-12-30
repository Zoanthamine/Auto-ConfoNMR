"""Offline checks for the internal candidate. This module has no activation API."""
from pathlib import Path
import hashlib
import re


# Each example must actually have run on both platforms. These names are
# independent of the tests discovered by CI, by design.
CASES = {
    "test_pbs_replacement_lost":
        ("integration-all", "test_integration_adapters.PBSContracts"),
    "test_pbs_replacement_cancel":
        ("integration-all", "test_integration_adapters.PBSContracts"),
    "test_pbs_replacement_restricted":
        ("integration-all", "test_integration_adapters.PBSContracts"),
    "test_pbs_replacement_refused":
        ("integration-all", "test_integration_adapters.PBSContracts"),
    "test_missing_witness_never_transfers_ownership":
        ("integration-all", "test_integration_adapters.PBSContracts"),
    "test_bound_port_survives_change_and_reconnect":
        ("integration-all", "test_integration_adapters.LocalContracts"),
    "test_unknown_after_commit_does_not_relaunch":
        ("integration-all", "test_integration_adapters.LocalContracts"),
    "test_second_entry_can_only_cancel_the_registered_attempt":
        ("integration-all", "test_integration_adapters.LocalContracts"),
    "test_preserve_reader_and_backup_on_power_loss":
        ("integration-all", "test_integration_adapters.Rollback"),
    "test_quiescent_copies_and_interrupted_upgrade":
        ("ledger-all", "test_ledger_continuity.Migration"),
    "test_active_and_uncertain_never_upgraded_or_restored":
        ("ledger-all", "test_ledger_continuity.Migration"),
    "test_no_receipt_on_interruption_and_no_write_port_on_reader":
        ("ledger-all", "test_ledger_continuity.Migration"),
    "test_local_snapshot_reaches_fixture_and_rejects_private_addition":
        ("architecture-all", "test_architecture_snapshots.IsolatedLocalTests"),
    "test_pbs_snapshot_reaches_fixture_and_rejects_private_addition":
        ("architecture-all", "test_architecture_snapshots.IsolatedPBSTests"),
    "test_missing_local_module_stops_before_publication":
        ("architecture-all", "test_architecture_snapshots.IsolatedLocalTests"),
    "test_missing_pbs_module_stops_before_publication":
        ("architecture-all", "test_architecture_snapshots.IsolatedPBSTests"),
    "test_return_to_prior_version_keeps_both_receipts_across_interruption":
        ("installer", "test_installer.InstallerTests"),
    "test_tamper_manifest_or_signature_and_replay":
        ("supply-all", "test_supply.SignatureTests"),
    "test_valid_fixture_never_authorizes_production":
        ("supply-all", "test_supply.SignatureTests"),
    "test_inventory_reproduces_from_inputs":
        ("supply-all", "test_supply.InventoryTests"),
    "test_matching_key_on_another_ledger_cannot_resolve_a_lost_receipt":
        ("wsl-all", "test_wsl_jobs.JobTests"),
    "test_old_receiver_cannot_skip_identity_or_create_an_intent":
        ("wsl-all", "test_wsl_jobs.JobTests"),
    "test_unknown_first_reply_stays_bound_to_original_instance":
        ("studio_runs", "test_studio_runs.Runs"),
    "test_prediction_with_memory_commit_and_no_publisher_imports":
        ("integration-all", "test_integration_publication_ports.ReportPorts"),
    "test_replay_without_runner_sampling_or_host":
        ("science_boundary", "test_science_boundary.ScienceBoundaryTests"),
}
REQUIRED = frozenset(CASES)
PLATFORMS = {"windows", "ubuntu"}
SCOPE = {"local-private", "pbs-offline"}


def contracts(folder, steps):
    """Extract observations from hashed runner output, never the declared case list."""
    found = set()
    for key in ("integration-all", "ledger-all", "architecture-all", "installer", "supply-all",
                "wsl-all", "studio_runs", "science_boundary"):
        record = steps[key]
        log = (Path(folder) / (key + ".log")).read_bytes()
        if (record["rc"] != 0 or record["ok"] is not True
                or hashlib.sha256(log).hexdigest() != record["log_sha256"]):
            raise ValueError("invalid runner record: " + key)
        for line in log.decode("utf8").splitlines():
            name = line.partition(" ")[0]
            if name in REQUIRED:
                group, cls = CASES[name]
                expected = f"{name} ({cls}.{name}) ... ok"
                if name in found or key != group or line != expected:
                    raise ValueError("missing success or duplicate: " + name)
                found.add(name)
    if found != REQUIRED:
        raise ValueError("missing contract")
    return found


def validate(results, *, commit, archive, scope, real, allowed_sites):
    if (not re.fullmatch("[a-f0-9]{40}", commit) or not re.fullmatch("[a-f0-9]{64}", archive)
            or commit == "0"*40 or archive == "0"*64 or set(results) != PLATFORMS):
        raise ValueError("missing source or platform")
    if set(scope) != SCOPE or real is not False or allowed_sites != []:
        raise ValueError("not an internal candidate")
    for key, row in results.items():
        if (row["platform"] != key or row["commit"] != commit or row["archive"] != archive
                or row["architecture"] is not True or row["approved_for_release"] is not False):
            raise ValueError("source, architecture or scope mismatch")
        cases = row["contracts"]
        if set(cases) != REQUIRED or len(cases) != len(REQUIRED):
            raise ValueError("contract coverage")
        if (type(row["differences"]) is not int or row["differences"] != 0 or row["templates_changed"] != []
                or type(row["samples"]) is not int or row["samples"] < 1):
            raise ValueError("science evidence needs review")
        if not all(row[k] != "0"*64 and re.fullmatch("[0-9a-f]{64}", row[k]) for k in
                   ("image", "snapshot", "transport", "report", "science", "compute")):
            raise ValueError("missing evidence")
    if any(results["windows"][key] != results["ubuntu"][key] for key in ("snapshot", "compute")):
        raise ValueError("inconsistent shared snapshot or compute payload")
    return True
