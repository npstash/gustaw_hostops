"""The daemon hostops: start of the unit gustaw-hostops.service."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from gustaw_vaultkeeper.audit import AuditLog
from gustaw_vaultkeeper.constants import EXPORTS_FOLDER
from gustaw_vaultkeeper.docker_engine import SdkDockerEngine
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.grants import HOSTOPS_SCHEMA, GrantsLoader
from gustaw_vaultkeeper.hostops.container_runner import ContainerRunner
from gustaw_vaultkeeper.hostops.dispatcher import OperationDispatcher
from gustaw_vaultkeeper.hostops.host_jobs import HostJobRunner
from gustaw_vaultkeeper.hostops.image_exporter import ImageExporter
from gustaw_vaultkeeper.hostops.run_request import SourceCheck
from gustaw_vaultkeeper.peer import LinuxPeerSource, PeerIdentification
from gustaw_vaultkeeper.server import SocketServer, bound_listener, systemd_listener


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hostops", description="Do host and Docker operations for the gustaw services.")
    parser.add_argument("--exports", type=Path, default=EXPORTS_FOLDER, help="the folder of the image tar files")
    parser.add_argument("--socket", help="bind this socket path; default: the socket of the socket unit")
    args = parser.parse_args(argv)

    engine = SdkDockerEngine()
    state = DockerState(engine)
    state.start()
    exporter = ImageExporter(engine, args.exports)
    exporter.clean()
    runner = ContainerRunner(engine, exporter)
    removed = runner.remove_leftovers()
    if removed:
        print(f"hostops: removed {removed} containers of a former run", file=sys.stderr)
    audit = AuditLog("hostops")
    dispatcher = OperationDispatcher(GrantsLoader("hostops", HOSTOPS_SCHEMA, state), engine, state, runner,
                                     HostJobRunner(), audit, sources=SourceCheck.at_start())
    identify = PeerIdentification(LinuxPeerSource(), engine, state).identify
    listener = bound_listener(args.socket) if args.socket else systemd_listener()
    print("hostops: serving", file=sys.stderr)
    SocketServer(listener, identify, dispatcher, audit).serve_forever()
    return 0
