"""Command line interface.

  python -m announcement_workflow demo                       # run every scenario end to end
  python -m announcement_workflow run events/01_normal.json --decision approve
  python -m announcement_workflow run events/01_normal.json --decision pending
  python -m announcement_workflow approve evt-1001 --decision approve --reviewer "Priya"
  python -m announcement_workflow replay                     # re-publish dead-lettered events
  python -m announcement_workflow serve --port 8080          # local mock webhook
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .approval import PresetApprover, PromptApprover
from .workflow import AnnouncementWorkflow, Result

EVENTS_DIR = Path(__file__).resolve().parent.parent / "events"


def _load_events(path: Path) -> list:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else [data]


def _print_result(res: Result) -> None:
    print(f"{res.status:<22} event={res.event_id}  {res.message}")
    if res.details:
        print("   " + json.dumps(res.details, ensure_ascii=False))


def _approver(decision: str):
    if decision == "approve":
        return PresetApprover(True, "cli-reviewer", "approved via --decision")
    if decision == "reject":
        return PresetApprover(False, "cli-reviewer", "rejected via --decision")
    if decision == "prompt":
        return PromptApprover()
    return None  # pending


def cmd_run(args: argparse.Namespace) -> int:
    wf = AnnouncementWorkflow(args.workdir, echo=args.verbose)
    try:
        events = _load_events(Path(args.event_file))
    except (OSError, json.JSONDecodeError) as exc:
        # Unreadable / malformed trigger file: log it and exit cleanly.
        print(f"REJECTED_INVALID       could not read event file: {exc}")
        return 2
    for ev in events:
        _print_result(wf.run(ev, _approver(args.decision)))
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    wf = AnnouncementWorkflow(args.workdir, echo=args.verbose)
    _print_result(wf.decide(args.event_id, args.decision == "approve", args.reviewer, args.reason))
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    wf = AnnouncementWorkflow(args.workdir, echo=args.verbose)
    results = wf.replay_failed()
    if not results:
        print("nothing to replay")
    for r in results:
        _print_result(r)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .webhook_server import serve
    serve(args.workdir, args.port)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir)
    if workdir.exists():
        shutil.rmtree(workdir)
    wf = AnnouncementWorkflow(workdir, base_delay=0.2, echo=args.verbose)
    approve = PresetApprover(True, "demo-reviewer", "demo approval")
    reject = PresetApprover(False, "demo-reviewer", "demo rejection")

    def load(name: str):
        return json.loads((EVENTS_DIR / name).read_text(encoding="utf-8"))

    steps = [
        ("1. Normal event, human approves", lambda: wf.run(load("01_normal.json"), approve)),
        ("2. Invalid event is rejected", lambda: wf.run(load("02_invalid.json"), approve)),
        ("3. Secret in notes is rejected", lambda: wf.run(load("05_secret_in_notes.json"), approve)),
        ("4. Publisher fails twice, recovers on attempt 3", lambda: wf.run(load("03_transient_failure.json"), approve)),
        ("5. Same event sent again (duplicate)", lambda: wf.run(load("01_normal.json"), approve)),
        ("6. Publisher keeps failing -> bounded retries -> dead-letter", lambda: wf.run(load("04_exhausted_failure.json"), approve)),
        ("7. Replay after connector recovers", None),
        ("8. Human declines a new draft", lambda: wf.run(
            {**load("01_normal.json"), "event_id": "evt-1006"}, reject)),
    ]
    for title, fn in steps:
        print(f"\n--- {title}")
        if fn is None:
            for r in wf.replay_failed():
                _print_result(r)
        else:
            _print_result(fn())

    outbox = sorted(p.name for p in (workdir / "outbox").glob("*.json"))
    print("\n=== Summary ===")
    print(f"outbox (mock 'sent' messages): {outbox}")
    print(f"dead_letter dir: {sorted(p.name for p in (workdir / 'dead_letter').glob('*.json'))}")
    print(f"log file: {wf.log_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="announcement_workflow", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--workdir", default="runtime", help="folder for state, logs, outbox (default: ./runtime)")
    p.add_argument("-v", "--verbose", action="store_true", help="echo log lines to stderr")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="process an event file (one event or a list)")
    r.add_argument("event_file")
    r.add_argument("--decision", choices=["approve", "reject", "prompt", "pending"], default="pending",
                   help="human approval: approve/reject now, prompt in terminal, or park as pending (default)")
    r.set_defaults(func=cmd_run)

    a = sub.add_parser("approve", help="resolve a pending draft")
    a.add_argument("event_id")
    a.add_argument("--decision", choices=["approve", "reject"], required=True)
    a.add_argument("--reviewer", required=True)
    a.add_argument("--reason", default="")
    a.set_defaults(func=cmd_approve)

    sub.add_parser("replay", help="re-publish approved events that hit the dead-letter queue").set_defaults(
        func=cmd_replay)

    s = sub.add_parser("serve", help="start the local mock webhook server")
    s.add_argument("--port", type=int, default=8080)
    s.set_defaults(func=cmd_serve)

    sub.add_parser("demo", help="run all scenarios in a clean workdir").set_defaults(func=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
