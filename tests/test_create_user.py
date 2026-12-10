"""Tests of packaging/create-user.sh with fakes of getent, groupadd, useradd, usermod, id and install."""
from __future__ import annotations

import subprocess
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT / "packaging" / "create-user.sh"

# Each fake keeps the state in files of $STATE and writes each call to $STATE/calls.
FAKES = {
    "getent": """
case "$1" in
  group) [ -f "$STATE/group" ] ;;
  passwd) [ -f "$STATE/user" ] && echo "gustaw:x:999:999::$STATE/home:/bin/bash" ;;
esac
""",
    "groupadd": 'touch "$STATE/group"\n',
    "useradd": 'touch "$STATE/user"\nmkdir -m 0700 "$STATE/home"\n',
    "usermod": "",
    "id": """
[ -f "$STATE/user" ] || exit 1
case "$1" in
  -u) echo 999 ;;
  -nG) echo "gustaw $(cat "$STATE/groups" 2>/dev/null)" ;;
esac
""",
    "install": 'mkdir -p "${@: -1}"\n',
}


def run_script(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    for name, body in FAKES.items():
        path = tools / name
        path.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "$STATE/calls"\n{body}')
        path.chmod(0o755)
    environment = {"PATH": f"{tools}:/usr/bin:/bin", "STATE": str(tmp_path)}
    return subprocess.run(["bash", str(SCRIPT)], env=environment, capture_output=True, text=True, check=False)


def calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "calls").read_text().splitlines()


def test_user_and_group_are_made_once(tmp_path: Path) -> None:
    result = run_script(tmp_path)
    assert result.returncode == 0, result.stderr
    made = calls(tmp_path)
    assert "groupadd --system gustaw" in made
    assert "useradd --system --gid gustaw --create-home --shell /bin/bash gustaw" in made
    assert "usermod --lock gustaw" in made
    assert (tmp_path / "home").stat().st_mode & 0o777 == 0o750
    (tmp_path / "calls").unlink()
    assert run_script(tmp_path).returncode == 0                  # a second run makes nothing new
    again = calls(tmp_path)
    assert not [c for c in again if c.startswith(("groupadd", "useradd"))]
    assert "usermod --lock gustaw" in again


def test_missing_home_is_made(tmp_path: Path) -> None:
    (tmp_path / "group").touch()
    (tmp_path / "user").touch()
    assert run_script(tmp_path).returncode == 0
    assert "install -d -m 0750 -o gustaw -g gustaw " + str(tmp_path / "home") in calls(tmp_path)
    assert (tmp_path / "home").stat().st_mode & 0o777 == 0o750


def test_privileged_group_stops_the_script(tmp_path: Path) -> None:
    for group in ("docker", "sudo", "admin"):
        (tmp_path / "groups").write_text(group)
        result = run_script(tmp_path)
        assert result.returncode == 1 and f"is in the group {group}" in result.stderr
    (tmp_path / "groups").write_text("dockers users")              # other groups are no error
    assert run_script(tmp_path).returncode == 0
