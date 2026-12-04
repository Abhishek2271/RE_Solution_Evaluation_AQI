"""Run from the project root using the existing gpu_enabled Conda environment."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .provider import FormalizationSettings
from .workflow import DEFAULT_GRAMMAR, DEFAULT_INPUT, DEFAULT_OUT, run_formalization, validate_saved_run


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Build a shared vocabulary and formalize saved LangExtract output as LESS.")
    commands = root.add_subparsers(dest="command", required=True)
    for command in ("vocabulary", "run"):
        sub = commands.add_parser(command, help="Build vocabulary locally" if command == "vocabulary" else "Generate and validate LESS")
        sub.add_argument("--input", type=Path, default=DEFAULT_INPUT)
        sub.add_argument("--out", type=Path, default=DEFAULT_OUT)
        sub.add_argument("--grammar", type=Path, default=DEFAULT_GRAMMAR)
        sub.add_argument("--model")
        sub.add_argument("--base-url")
        sub.add_argument("--batch-size", type=int, default=8)
        sub.add_argument("--workers", type=int, default=4)
        sub.add_argument("--max-output-tokens", type=int, default=8192)
        sub.add_argument("--repair-attempts", type=int, default=2)
        sub.add_argument("--limit", type=int)
        sub.add_argument("--ids", help="Comma-separated original requirement IDs")
        sub.add_argument("--dry-run", action="store_true", help="Write vocabulary/grammar/request plan without API calls")
    sub = commands.add_parser("validate", help="Check a saved .ess export and its traceability without API calls")
    sub.add_argument("--run", type=Path, default=DEFAULT_OUT)
    sub = commands.add_parser("reexport", help="Remove technical metadata from a saved .ess without model calls")
    sub.add_argument("--run", type=Path, default=DEFAULT_OUT)
    sub.add_argument("--grammar", type=Path, default=DEFAULT_GRAMMAR)
    return root


def main(argv=None) -> int:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    args = parser().parse_args(argv)
    try:
        if args.command == "validate":
            result = validate_saved_run(args.run)
        elif args.command == "reexport":
            from .reexport import reexport_saved_run
            result = reexport_saved_run(args.run, args.grammar)
        else:
            settings = FormalizationSettings.from_environment(
                model=args.model, base_url=args.base_url, batch_size=args.batch_size, workers=args.workers,
                max_output_tokens=args.max_output_tokens, repair_attempts=args.repair_attempts)
            result = run_formalization(args.input, args.out, args.grammar, settings,
                                       dry_run=args.dry_run, vocabulary_only=args.command == "vocabulary",
                                       limit=args.limit, ids=args.ids.split(",") if args.ids else None)
        # Full per-record details are saved, not printed into the terminal.
        public = {k: v for k, v in result.items() if k not in {"config", "execution", "artifact_hashes"}}
        print(json.dumps(public, ensure_ascii=False, indent=2))
        return 1 if result.get("status") == "failed" else 0
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"LESS workflow failed ({type(exc).__name__}). Check the local packages, input and provider configuration.", file=sys.stderr)
        return 1
