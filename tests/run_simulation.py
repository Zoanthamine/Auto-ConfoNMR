"""Run the required portion of the S02–S05 suite. stdout is a single evidence document."""
import argparse
import json
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent)]
from simlab import gate, supervisor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layer", choices=("commands", "endpoint", "full", "changes", "candidate"))
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Optimized simulation cannot be verified")
    if args.layer == 'changes':
        args.layer = gate.changes(TESTS.parent)
    if args.layer == 'candidate':
        args.layer = 'full'
    suite = gate.discover(TESTS, args.layer)
    result = unittest.TextTestRunner(verbosity=2, resultclass=gate.Observed).run(suite)
    tested = gate.validate(result, args.layer, sys.platform)
    proof = supervisor.compare(args.layer)
    proof['tests'] = tested
    print(json.dumps(proof, ensure_ascii=False, sort_keys=True, allow_nan=False))


if __name__ == '__main__':
    main()
