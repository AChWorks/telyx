# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Telyx machine CLI and optional interactive operator entry points."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from .config import TelyxError, configure, state_directory, xdg_base_directory
from .diagnostic import exception_details
from .local_api import request


def report_options(parser):
    format_group = parser.add_mutually_exclusive_group()
    format_group.add_argument("--json", action="store_true", help="Always emit the original machine-readable JSON")
    format_group.add_argument("--verbose", action="store_true", help="Show a detailed human-readable report")


def emit(result, args, *, ensure_ascii=False, flush=True):
    # Machine APIs, protocol streams and unattended calls remain byte-for-byte
    # JSON. Only explicitly human management commands negotiate presentation.
    human = (args.command in ("status", "configure", "backup", "retention", "tunnel")
             and getattr(args, "action", None) != "run"
             and not getattr(args, "json", False)
             and (getattr(args, "verbose", False) or sys.stdout.isatty()))
    if human:
        from .presentation import write_cli_report
        write_cli_report(result, args.command, action=getattr(args, "action", None),
                         verbose=getattr(args, "verbose", False))
    else:
        print(json.dumps(result, ensure_ascii=ensure_ascii),
              file=sys.stderr if args.command in ("serve", "mcp") else sys.stdout, flush=flush)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path,
                        default=xdg_base_directory("XDG_STATE_HOME", ".local/state") / "telyx")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="Run the shared session core and private HTTP API")
    report_options(sub.add_parser("status", help="Discover the running core and configured identities"))
    interactive_parser = sub.add_parser("interactive", help="Open the interactive terminal menu")
    interactive_parser.add_argument("--offer-tunnel", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("enroll", help="Guided operator login or adoption of an enrolled account")
    edit = sub.add_parser("configure", help="Validate and install a private account configuration with the core stopped")
    edit.add_argument("file", type=Path)
    report_options(edit)
    backup = sub.add_parser("backup",help="Manage private state snapshots or portable settings")
    backup.add_argument("action",choices=("create","verify","restore","export-settings","import-settings"))
    backup.add_argument("snapshot",type=Path,metavar="PATH",help="Snapshot directory or settings JSON file")
    report_options(backup)
    retention = sub.add_parser("retention", help="Preview or explicitly apply configured retention with the core stopped")
    retention.add_argument("--apply", action="store_true", help="Apply the previewed retention policy and reclaim storage")
    report_options(retention)
    call = sub.add_parser("call", help="Invoke a method with a JSON object on stdin")
    discovery = "Use 'telyx call capabilities' with a JSON query or method on stdin; {} lists all."

    def public_method(name):
        # Only a concrete call needs to load the typed public method registry.
        from .surface import PUBLIC_METHODS
        if name == "status" or name not in PUBLIC_METHODS:
            raise argparse.ArgumentTypeError("unknown public call method. " + discovery)
        return name

    # Validate against the exact registered methods only when one is supplied.
    # Do not emit the catalog in help or for unknown methods.
    call.add_argument("method", type=public_method, metavar="METHOD",
                      help=discovery + " Use 'telyx status' for account discovery.")
    private_call = sub.add_parser("operator-call", help="Invoke a private owner phonebook method with JSON on stdin")

    def private_method(name):
        from .models import PRIVATE_PHONEBOOK_METHODS
        if name not in PRIVATE_PHONEBOOK_METHODS and name not in ("account_operation", "account_operation_list"):
            raise argparse.ArgumentTypeError("unknown private phonebook call method")
        return name

    private_call.add_argument("method", type=private_method, metavar="METHOD")
    poll = sub.add_parser("poll-updates", help="Capture native bot updates into the Journal, optionally consume captured pages")
    poll.add_argument("--network", choices=("main","test"), required=True)
    poll.add_argument("--account", required=True)
    poll.add_argument("--target", required=True)
    poll.add_argument("--limit", type=int)
    poll.add_argument("--wait-seconds", type=int, default=20)
    poll.add_argument("--timeout-seconds", type=float, default=30.0)
    poll.add_argument("--follow", action="store_true", help="Keep polling while pages can be processed")
    poll.add_argument("--acknowledge", action="store_true",
                      help="Own polling and acknowledge every complete authorized captured page after emitting it")
    mcp = sub.add_parser("mcp", help="Run an independent MCP adapter to the local core")
    mcp.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    tunnel = sub.add_parser("tunnel", help="Manage the optional local Secure MCP Tunnel")
    tunnel.add_argument("action", choices=("status", "start", "stop", "restart", "doctor", "enable",
                                           "disable", "remove", "recover", "run", "update-pause", "update-resume"))
    report_options(tunnel)
    args = parser.parse_args()
    if args.command is None:
        args.command = "interactive"
    try:
        # All task-created state and sidecars should be private by default.
        os.umask(0o077)
        if args.command in ("interactive", "enroll"):
            from .operator import interactive
            return interactive(args.state, enroll=args.command == "enroll",
                               offer_tunnel=getattr(args, "offer_tunnel", False))
        if args.command=="backup":
            if args.action in ("export-settings", "import-settings"):
                from .config import export_settings, import_settings
                importing = args.action == "import-settings"
                state = state_directory(args.state, create=importing)
                action = import_settings if importing else export_settings
                result = action(state, args.snapshot.expanduser().absolute())
            else:
                from .backup import create, verify, restore
                result=(create(args.state,args.snapshot) if args.action=="create" else
                        verify(args.snapshot) if args.action=="verify" else restore(args.state,args.snapshot))
            emit(result, args)
            return 0 if result.get("ok") else 1
        state = state_directory(args.state, create=args.command == "configure")
        if args.command == "configure":
            emit(configure(state, args.file.expanduser().absolute()), args, flush=False)
            return 0
        if args.command == "tunnel":
            from .tunnel import TunnelManager
            manager = TunnelManager(state)
            if args.action == "run":
                manager.run_native()
            result = manager.action(args.action)
            emit(result, args)
            return 0 if result.get("ok") else 1
        if args.command == "retention":
            from .retention import cleanup
            result = cleanup(state, apply=args.apply)
            emit(result, args, flush=False)
            return 0 if result.get("ok") else 1
        if args.command == "poll-updates":
            from .polling import consume_updates
            from pydantic import ValidationError
            options={key:getattr(args,key) for key in
                ("network","account","target","limit","wait_seconds","timeout_seconds")}
            def emit_page(value):
                print(json.dumps(value,ensure_ascii=False),flush=True)
            try:
                result=asyncio.run(consume_updates(state,options,follow=args.follow,
                                                   acknowledge=args.acknowledge,emit=emit_page))
            except ValidationError as exc:
                from .models import BotActorUpdates
                from .diagnostic import validation_issues
                raise TelyxError("invalid_request",issues=validation_issues(exc,BotActorUpdates)) from None
            emit_page({"phase":"finished",**result})
            return 0 if result.get("ok") else 1
        if args.command == "serve":
            from .local_api import serve
            asyncio.run(serve(state))
            return 0
        if args.command == "mcp":
            from .mcp_adapter import serve_stdio, serve_mcp
            if args.transport == "stdio":
                asyncio.run(serve_stdio(state))
            else:
                asyncio.run(serve_mcp(state))
            return 0
        if args.command == "status":
            result = asyncio.run(request(state, "status"))
        else:
            try:
                payload = json.load(sys.stdin)
                if not isinstance(payload, dict):
                    raise ValueError()
            except (ValueError, UnicodeError):
                raise TelyxError("invalid_request") from None
            if args.command == "operator-call":
                result = asyncio.run(request(state, args.method, payload, operator=True))
            else:
                result = asyncio.run(request(state, args.method, payload))
        emit(result, args)
        return 0 if result.get("ok") is True else 1
    except TelyxError as exc:
        result = {"ok": False, "error": exc.details}
    except KeyboardInterrupt:
        result = {"ok": False, "error": {"kind": "interrupted"}}
    except Exception as exc:
        result = {"ok": False, "error": {"kind": "local_failure", "type": type(exc).__name__,
                                         **exception_details(exc)}}
    emit(result, args, ensure_ascii=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
