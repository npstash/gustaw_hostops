"""Tests of packaging/build-deb.sh: the control fields, the files, the modes, the owners and the maintainer scripts."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent
PACKAGE = "gustaw-hostops"
VERSION = (PROJECT / "packaging" / "VERSION").read_text().strip()
OPT = f"/opt/{PACKAGE}"


@pytest.fixture(scope="module")
def deb(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out_dir = tmp_path_factory.mktemp("deb")
    result = subprocess.run(["bash", str(PROJECT / "packaging" / "build-deb.sh"), str(out_dir)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    path = out_dir / f"{PACKAGE}_{VERSION}_all.deb"
    assert result.stdout.strip() == str(path)
    return path


@pytest.fixture(scope="module")
def scripts(deb: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    control = tmp_path_factory.mktemp("control")
    subprocess.run(["dpkg-deb", "--control", str(deb), str(control)], check=True)
    return control


def field(deb: Path, name: str) -> str:
    return subprocess.run(["dpkg-deb", "--field", str(deb), name], capture_output=True, text=True,
                          check=True).stdout.strip()


def contents(deb: Path) -> dict[str, tuple[str, str]]:
    """Each path of the package with its mode string and its owner."""
    lines = subprocess.run(["dpkg-deb", "--contents", str(deb)], capture_output=True, text=True,
                           check=True).stdout.splitlines()
    entries: dict[str, tuple[str, str]] = {}
    for line in lines:
        mode, owner, _size, _date, _time, path = line.split(maxsplit=5)
        entries[path.removeprefix(".").rstrip("/") or "/"] = (mode, owner)
    return entries


def expected_files() -> set[str]:
    code = {f"{OPT}/src/{path.relative_to(PROJECT / 'src')}"
            for path in (PROJECT / "src" / "gustaw_hostops").rglob("*.py") if "__pycache__" not in path.parts}
    return code | {
        f"{OPT}/src/main.py",
        f"{OPT}/requirements.txt",
        f"{OPT}/packaging/create-user.sh",
        "/usr/lib/systemd/system/gustaw-hostops.service",
        "/usr/lib/systemd/system/gustaw-hostops.socket",
        "/usr/lib/tmpfiles.d/gustaw-hostops.conf",
        f"/usr/share/doc/{PACKAGE}/hostops.example.yaml",
        f"/usr/share/doc/{PACKAGE}/copyright",
    }


def test_control_fields(deb: Path) -> None:
    assert field(deb, "Package") == PACKAGE and field(deb, "Version") == VERSION
    assert field(deb, "Architecture") == "all"
    assert field(deb, "Maintainer") == "npstash <45963326+npstash@users.noreply.github.com>"
    depends = [item.strip() for item in field(deb, "Depends").split(",")]
    assert depends == ["python3 (>= 3.12)", "python3 (<< 3.15)", "python3-venv", "systemd", "docker.io | docker-ce"]
    assert int(field(deb, "Installed-Size")) > 0


def test_files_modes_and_owners(deb: Path) -> None:
    entries = contents(deb)
    files = {path for path, (mode, _owner) in entries.items() if not mode.startswith("d")}
    assert files == expected_files()
    for path, (mode, owner) in entries.items():
        assert owner == "root/root", path
        assert mode[5] == "-" and mode[8] == "-", f"{path} is writable by the group or others: {mode}"
        if mode.startswith("d") or path == f"{OPT}/packaging/create-user.sh":
            assert mode[1:] == "rwxr-xr-x", path
        else:
            assert mode == "-rw-r--r--", path
    assert not [path for path in entries if path.startswith("/etc")]          # the configuration is not in the package
    unit = (PROJECT / "systemd" / "gustaw-hostops.service").read_text()
    assert f"ExecStart={OPT}/.venv/bin/python {OPT}/src/main.py " in unit     # the unit starts the installed code


def test_maintainer_scripts(scripts: Path) -> None:
    for name in ("postinst", "prerm", "postrm"):
        path = scripts / name
        assert path.stat().st_mode & 0o777 == 0o755, name
        assert path.read_text().startswith("#!/bin/sh\n") and "\nset -e\n" in path.read_text(), name
        subprocess.run(["sh", "-n", str(path)], check=True)
    postinst = (scripts / "postinst").read_text()
    for line in ('[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"',
                 'rm -rf "$VENV"',
                 '"$VENV/bin/python" -m pip install --no-input --disable-pip-version-check -r "$ROOT/requirements.txt"',
                 '"$ROOT/packaging/create-user.sh"',
                 "systemd-tmpfiles --create /usr/lib/tmpfiles.d/gustaw-hostops.conf",
                 "if [ ! -d /run/systemd/system ]; then",
                 "systemctl daemon-reload",
                 'if [ -f "$CONFIG" ]; then',
                 "systemctl enable $UNITS",
                 "systemctl restart $UNITS"):
        assert line in postinst, line
    assert "CONFIG=/etc/gustaw-hostops/hostops.yaml" in postinst
    # The steps without a configuration name the example; the script never writes a deploy root.
    assert "/usr/share/doc/gustaw-hostops/hostops.example.yaml $CONFIG" in postinst
    assert "deploy_root:" not in postinst
    # pip runs after the venv, and the user exists before the tmpfiles entry needs its group.
    assert postinst.index("python3 -m venv") < postinst.index("pip install") < \
        postinst.index("create-user.sh") < postinst.index("systemd-tmpfiles")
    prerm = (scripts / "prerm").read_text()
    assert "systemctl stop $UNITS" in prerm and "systemctl disable $UNITS" in prerm
    assert 'UNITS="gustaw-hostops.service gustaw-hostops.socket"' in prerm
    postrm = (scripts / "postrm").read_text()
    assert 'rm -rf "$ROOT/.venv"' in postrm and "rm -rf /var/lib/gustaw-hostops" in postrm
    assert 'if [ "$1" = purge ]; then' in postrm
    commands = [line for line in postrm.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in commands if "/etc" in line]                  # purge keeps the configuration
    assert "userdel" not in postrm and "groupdel" not in postrm
