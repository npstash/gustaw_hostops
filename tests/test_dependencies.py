"""The copy of the reference code of the rule submodule-dependencies is unchanged."""
from __future__ import annotations

from pathlib import Path

import pytest

from gustaw_vaultkeeper.dependencies import DependencyError, find

PROJECT = Path(__file__).resolve().parent.parent
COPY = PROJECT / "src" / "gustaw_vaultkeeper" / "dependencies.py"


def test_the_copy_is_the_reference_code() -> None:
    try:
        kit = find("maya-agent-kit", start=PROJECT)
    except DependencyError:
        pytest.skip("maya-agent-kit is not found")
    assert COPY.read_bytes() == (kit / "rules" / "submodule-dependencies.py").read_bytes()
