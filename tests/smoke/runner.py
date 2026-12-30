"""Command line of the smoke tests (``scripts/smoke.py``)."""

from __future__ import annotations

import argparse
import asyncio
import re
import tempfile
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from .agents import AgentDriver
from .checks import Context, check_claude, check_hubspot, check_mcp, check_workflow, remove
from .claude import DEFAULT_MODEL, MODELS, GuardedClaude
from .compare import check_compare
from .keys import read_key
from .lock import state_lock
from .manifest import Run, unfinished_runs
from .portal import Portal
from .report import Abort, Report, SmokeError, explain
from .rights import check_rights
from .settings import KNOWLEDGE, ROOT, Options, close, connect, load_sandbox

CHECKS: dict[str, Callable[[Context], Awaitable[None]]] = {
    "hubspot": check_hubspot,
    "mcp": check_mcp,
    "claude": check_claude,
    "workflow": check_workflow,
}
#: Not a part of ``all``: these are asked for by name.
EXTRA = {"rights": check_rights, "compare": check_compare}
VARIABLE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
INTERRUPTED = 130


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="smoke.py", description=__doc__)
    parser.add_argument("what", choices=[*CHECKS, *EXTRA, "all", "cleanup"])
    parser.add_argument("--backend", choices=("emulator", "live"), default="emulator")
    parser.add_argument("--allow-live-sandbox", action="store_true", help="required for live")
    parser.add_argument(
        "--allow-writes", action="store_true", help="create test records and delete them again"
    )
    parser.add_argument(
        "--allow-claude",
        action="store_true",
        help="start real Claude sessions on your subscription (claude: 2, workflow: 1)",
    )
    parser.add_argument("--claude-model", choices=MODELS, default=DEFAULT_MODEL)
    parser.add_argument("--env-file", type=Path, help="file with the HubSpot key (live only)")
    parser.add_argument(
        "--key-variable",
        help="rights only: the variable with the key, if it is not the one in --config",
    )
    parser.add_argument("--config", type=Path, help="hubspot_sandbox.yaml (live only)")
    parser.add_argument("--state-dir", type=Path, default=ROOT / "state" / "smoke")
    parser.add_argument("--knowledge", type=Path, default=KNOWLEDGE, help="articles as JSONL")
    parser.add_argument("--time-limit", type=float, default=600.0, help="seconds per write test")
    parser.add_argument(
        "--apply", action="store_true", help="cleanup: really delete (default: only list)"
    )
    args = parser.parse_args(argv)
    if args.key_variable is not None:
        # Another check would hand the key to the MCP server and to Claude.
        if args.what != "rights":
            parser.error("--key-variable is only for the check rights")
        if not VARIABLE.fullmatch(args.key_variable):  # perhaps the key itself: never shown
            parser.error("--key-variable needs the name of a variable, such as MY_KEY")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    report = Report()
    with tempfile.TemporaryDirectory(prefix="saf-smoke-", ignore_cleanup_errors=True) as work:
        options = Options(
            backend=args.backend,
            # the emulator ends with this process: its manifests are of no use later
            state=args.state_dir if args.backend == "live" else Path(work) / "state",
            work=Path(work),
            allow_live=args.allow_live_sandbox,
            allow_writes=args.allow_writes,
            env_file=args.env_file,
            key_variable=args.key_variable,
            config=args.config,
            knowledge=args.knowledge,
            time_limit=args.time_limit,
        )
        try:
            with exclusive(options, writes=args.apply or args.allow_writes):
                asyncio.run(_job(args, options, report))
        except SmokeError as exc:
            report.failed("start", "state directory", str(exc))
        except KeyboardInterrupt:
            keep_server_logs(options, report, args.state_dir)
            report.note("Interrupted.")
            show_leftovers(options, report)
            report.finish()
            return INTERRUPTED
        if report.count("FAIL"):
            keep_server_logs(options, report, args.state_dir)
    return report.finish()


def keep_server_logs(options: Options, report: Report, state: Path) -> None:
    """Copies the MCP server's log, without secrets, out of the temporary folder."""
    folder = state / "logs" / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    for log in sorted(options.work.rglob("*_server.log")):
        text = log.read_text(encoding="utf-8", errors="replace")
        if text.strip():
            folder.mkdir(parents=True, exist_ok=True)
            (folder / log.name).write_text(report.redact(text), encoding="utf-8")
            report.note(f"MCP server log: {folder / log.name}")


def _job(args: argparse.Namespace, options: Options, report: Report) -> Coroutine[None, None, None]:
    if args.what == "cleanup":
        return cleanup(options, report, args.apply)
    names = list(CHECKS) if args.what == "all" else [args.what]
    claude = claude_driver(args.claude_model) if args.allow_claude else None
    return run_checks(Context(options, report, claude), names)


def claude_driver(model: str) -> AgentDriver:
    return GuardedClaude(model)


def exclusive(options: Options, *, writes: bool) -> AbstractContextManager[None]:
    return state_lock(options.state) if options.live and writes else nullcontext()


# ------------------------------------------------------------------ the checks


async def run_checks(ctx: Context, names: Sequence[str]) -> None:
    show_leftovers(ctx.options, ctx.report)
    if any(name != "claude" for name in names):
        ctx.connection = await open_portal(ctx)
    try:
        for name in names:
            await _run_check(ctx, name)
    finally:
        if ctx.connection is not None:
            await close(ctx.connection.backend)


async def _run_check(ctx: Context, name: str) -> None:
    if name != "claude" and ctx.connection is None:
        ctx.report.skipped(name, "all steps", "no accepted connection to HubSpot")
        return
    try:
        await (CHECKS | EXTRA)[name](ctx)
    except Exception as exc:
        ctx.report.failed(name, "run", explain(exc))


async def open_portal(ctx: Context) -> Portal | None:
    options, report = ctx.options, ctx.report
    try:
        if options.live:
            with report.step("connection", "key and portal id are set"):
                auth = load_sandbox(options.config).auth
                usual = str(auth.get("token_env_var", "HUBSPOT_SANDBOX_TOKEN"))
                chosen = options.key_variable or usual
                key = read_key(options.env_file, chosen, report)
                # the adapter looks for it under the usual name
                ctx.key = replace(key, variable=usual, env={usual: key.env[chosen]})
        else:
            report.skipped("connection", "key and portal id are set", "the emulator needs no key")
        with report.step("connection", "the portal guard accepts the portal") as detail:
            portal = await connect(options, ctx.key)
            detail.text = f"{options.backend} portal {portal.portal_id}"
            return portal
    except Abort:
        return None


# ------------------------------------------------------------------ leftovers of earlier runs


def show_leftovers(options: Options, report: Report) -> None:
    runs, damaged = unfinished_runs(options.state)
    for run in runs:
        report.note(f"run {run.record.run_id} is not cleaned up (or still runs): {_contents(run)}")
    for path in damaged:
        report.failed("leftovers", path.name, "the manifest cannot be trusted; check it by hand")
    if runs:
        report.note("Use the cleanup command to delete what these runs left in HubSpot.")


def _contents(run: Run) -> str:
    known = [e.label for e in run.record.left()]
    unknown = [f"{p.kind} with unknown outcome" for p in run.record.pending]
    others = [f"companies {i} (added by others, never deleted)" for i in run.record.others]
    return ", ".join([*known, *unknown, *others]) or "nothing listed"


async def cleanup(options: Options, report: Report, apply: bool) -> None:
    """Deletes what earlier runs left, from their manifests only. Lists it without ``--apply``."""
    check = "cleanup"
    if not options.live:
        report.skipped(check, "earlier runs", "the emulator keeps nothing between runs")
        return
    runs, damaged = unfinished_runs(options.state)
    for path in damaged:
        report.failed(check, path.name, "the manifest cannot be trusted; check it by hand")
    if not runs:
        report.passed(check, "earlier runs", f"no unfinished run in {options.state}")
        return
    if not apply:
        for run in runs:
            report.skipped(check, run.record.run_id, f"dry run, would delete: {_contents(run)}")
        return
    await _clean_runs(Context(options, report), runs)


async def _clean_runs(ctx: Context, runs: Sequence[Run]) -> None:
    ctx.connection = await open_portal(ctx)
    if ctx.connection is None:
        return
    try:
        for run in runs:
            record = run.record
            if (record.backend, record.portal_id) != ("live", ctx.portal.portal_id):
                reason = f"not cleaned, it belongs to another portal: {_contents(run)}"
                ctx.report.failed("cleanup", record.run_id, reason)
                continue
            await remove(ctx, "cleanup", run, later=True)
    finally:
        await close(ctx.connection.backend)
