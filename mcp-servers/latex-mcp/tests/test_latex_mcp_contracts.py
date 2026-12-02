"""This server can build its tool results from the shared contracts (W1-07)."""

import citeguard_contracts


def test_shared_contracts_are_importable() -> None:
    assert citeguard_contracts.__version__
