"""The ephemeral namespace and signer are available only to the isolated test host."""
from supply_verify import (RELEASES, TARGETS, check_files, check_signature, encode,
                           validate, verify_release)

TEST_NS = "confonmr-fixture-v1"


def verify_fixture(*, raw, signature, directory, public, pinned):
    check_signature(raw, signature, public, pinned, "fixture", "ssh-keygen", TEST_NS)
    check_files(directory, pinned)
