"""Keep the temp folders of pytest in .local_assets/ of the item (rule tests-and-ci).

pytest makes --basetemp without its parent folder. .local_assets/ is gitignored, thus a new clone
or a CI checkout does not have it. This file makes the parent folder and gives an absolute path,
also when pytest starts in another folder.
"""
import os
from pathlib import Path

import pytest
from peercred_rpc import HostPathGuard, NotGranted, PathKind

BASETEMP: Path = Path(__file__).resolve().parent / ".local_assets" / "pytest"


def pytest_configure(config: pytest.Config) -> None:
    # A --basetemp on the command line has priority.
    if config.option.basetemp:
        return
    BASETEMP.parent.mkdir(parents=True, exist_ok=True)
    config.option.basetemp = str(BASETEMP)


def unsafe_parents(folder: Path) -> str:
    """The reason why the parents of `folder` fail the parent check of the path guard, or "" if they pass."""
    try:
        HostPathGuard(lambda: []).check(str(folder), kind=PathKind.FOLDER, owner=os.getuid(), parents=True)
    except NotGranted as exc:
        return exc.detail
    return ""


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    # A daemon that runs a script as root refuses a folder with an unsafe parent, e.g. a parent of mode 0777.
    # Such a test cannot pass in a clone below such a parent.
    BASETEMP.mkdir(parents=True, exist_ok=True)
    reason = unsafe_parents(BASETEMP)
    if not reason:
        return
    skip = pytest.mark.skip(reason=f"target_safe_parents is not available: {reason}")
    for item in items:
        if "target_safe_parents" in item.keywords:
            item.add_marker(skip)
