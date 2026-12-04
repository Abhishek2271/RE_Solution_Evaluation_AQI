"""Commands run locally with the existing gpu_enabled Conda environment."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from requirements_extraction_pipeline.storage import read_json
from .workflow import (DEFAULT_CANDIDATES, DEFAULT_INCOMING, DEFAULT_PREPARED, DEFAULT_RUN,
                       DEFAULT_WORKBOOK, check_pdf, compare_prepared, initialize, scan, watch)


def parser():
    root = argparse.ArgumentParser(description="Monitor local PDF revisions using traceable clause comparisons; no LLM calls.")
    commands = root.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Freeze the current PDF/clauses and generate a baseline self-check")
    init.add_argument("--prepared", type=Path, default=DEFAULT_PREPARED)
    init.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    init.add_argument("--out", type=Path, default=DEFAULT_RUN)
    init.add_argument("--incoming", type=Path, default=DEFAULT_INCOMING)
    init.add_argument("--source-id", default="S01")
    init.add_argument("--version", default="IATF 16949:2016")
    init.add_argument("--workbook", type=Path, default=DEFAULT_WORKBOOK)
    init.add_argument("--no-workbook", action="store_true")
    init.add_argument("--no-xlsx", action="store_true")
    compare = commands.add_parser("compare", help="Compare two already-prepared complete PDFs")
    compare.add_argument("--previous", type=Path, required=True)
    compare.add_argument("--current", type=Path, required=True)
    compare.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    compare.add_argument("--workbook", type=Path, default=DEFAULT_WORKBOOK)
    compare.add_argument("--no-workbook", action="store_true")
    compare.add_argument("--no-xlsx", action="store_true")
    compare.add_argument("--previous-version")
    compare.add_argument("--current-version")
    compare.add_argument("--source-id", default="S01")
    compare.add_argument("--out", type=Path, required=True)
    compare.add_argument("--clause-map", type=Path, help="Optional reviewed old-number to new-number JSON mapping")
    compare.add_argument("--allow-structural-change", action="store_true")
    for command in ("check", "scan", "watch", "status"):
        sub = commands.add_parser(command)
        sub.add_argument("--run", type=Path, default=DEFAULT_RUN)
        if command == "status":
            continue
        sub.add_argument("--device", choices=("auto", "cpu", "cuda"), default="cuda")
        sub.add_argument("--ocr", action="store_true")
        sub.add_argument("--cache-dir", type=Path, default=Path(".cache/docling"))
        sub.add_argument("--clause-map", type=Path)
        sub.add_argument("--allow-structural-change", action="store_true")
        if command == "check":
            sub.add_argument("--pdf", type=Path, required=True)
            sub.add_argument("--version")
        else:
            sub.add_argument("--folder", type=Path)
            sub.add_argument("--pattern", default="*.pdf")
            if command == "watch":
                sub.add_argument("--interval", type=int, default=60)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "init":
            result = initialize(args.prepared, args.candidates, args.out,
                workbook=None if args.no_workbook else args.workbook, incoming=args.incoming,
                source_id=args.source_id, version=args.version, excel=not args.no_xlsx)
        elif args.command == "status":
            state = read_json(args.run / "monitor.json")
            result = {"baseline_policy": state["baseline_policy"], "incoming": state["incoming"],
                      "comparisons": len(state["checks"]), "revision_comparisons": sum(not c["baseline_check"] for c in state["checks"]),
                      "last_check_at": state["last_check_at"], "dashboard": str((args.run / "review.html").resolve()),
                      "last_scan": state.get("last_scan"), "monitoring_mode": "local folder; run watch or schedule scan", "api_calls": 0}
        else:
            mapping = read_json(args.clause_map) if args.clause_map else None
            common = {"clause_map": mapping, "allow_structural_change": args.allow_structural_change}
            if args.command == "compare":
                result = compare_prepared(args.previous, args.current, args.candidates, args.out,
                    workbook=None if args.no_workbook else args.workbook, previous_version=args.previous_version,
                    current_version=args.current_version, source_id=args.source_id, excel=not args.no_xlsx, **common)
            else:
                common.update(device=args.device, ocr=args.ocr, cache_dir=args.cache_dir)
                if args.command == "check":
                    result = check_pdf(args.pdf, args.run, version=args.version, **common)
                elif args.command == "scan":
                    result = scan(args.run, args.folder, args.pattern, **common)
                else:
                    result = watch(args.run, interval=args.interval, folder=args.folder, pattern=args.pattern,
                                   callback=lambda update: print(json.dumps(update, ensure_ascii=False), flush=True), **common)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("errors") else 0
    except (ValueError, FileNotFoundError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Monitoring failed ({type(exc).__name__}); check conversion dependencies, input integrity and report access.", file=sys.stderr)
        return 1
