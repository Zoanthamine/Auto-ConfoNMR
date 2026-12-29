"""Replay named legacy cases, keeping a missing or renamed sample visible in CI."""
from pathlib import Path
import csv
import unittest


def load_tests(loader, tests, pattern):
    path = Path(__file__).with_name("architecture") / "samples.csv"
    with path.open(encoding="utf-8", newline="") as stream:
        samples = list(csv.DictReader(stream))
    expected = {"studio", "cli", "portable", "local", "pbs", "ledger", "report"}
    if len(samples) != len(expected) or {row["case"] for row in samples} != expected:
        raise ValueError("A01 compatibility cases missing or duplicated")
    names = [row[k] for row in samples for k in ("positive", "negative")]
    if len(set(names)) != len(names) or not all(all(row.values()) for row in samples):
        raise ValueError("Invalid compatibility contract")
    return loader.loadTestsFromNames(names)
