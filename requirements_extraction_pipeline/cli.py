"""Python command-line interface for preparation, extraction and offline comparison."""

from __future__ import annotations

import argparse
import json
import os
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .settings import ExtractionSettings
from .classification import DEFAULT_STRENGTH_GUIDE
from .few_shot import DEFAULT_FEW_SHOT_PROFILE

DEFAULT_PDF = Path("source/IATF_16949_2016_1.Ausgabe_Oktober_2016_en.pdf")
DEFAULT_WORKBOOK = Path("../Solution_Quality_Requirements_Management_E100_EN.xlsx")
DEFAULT_EXTRACTION = Path("runs/iatf/few-shot-extraction")


def page_range(value: str) -> tuple[int, int]:
    try:
        start, end = map(int, value.split(":"))
        if start < 1 or end < start:
            raise ValueError
        return start, end
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use inclusive PDF pages START:END, e.g. 24:28.") from exc


def doctor() -> dict:
    packages = {}
    for name in ("docling", "langextract", "openai", "openpyxl", "torch"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    gpu = {"available": False}
    if packages["torch"]:
        import torch
        gpu = {"available": torch.cuda.is_available(), "cuda_version": torch.version.cuda,
               "name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}
    return {"python": sys.executable, "python_version": sys.version.split()[0], "packages": packages,
            "gpu": gpu, "openrouter_api_key_set": bool(os.getenv("OPENROUTER_API_KEY", "").strip())}


def add_conversion_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pdf", type=Path, default=DEFAULT_PDF)
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument("--pages", type=page_range, help="Inclusive PDF pages START:END; default is whole PDF")
    parser.add_argument("--ocr", action="store_true", help="Enable OCR; default uses the existing text layer")
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/docling"))


def add_extraction_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default=None, help="Defaults to OPENROUTER_MODEL or qwen/qwen3.7-max")
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--strength-guide", default=None, help="PPTX classification table; default source/requirement_strength.pptx")
    few_shot = parser.add_mutually_exclusive_group()
    few_shot.add_argument("--few-shot-profile", default=None, help="Curated workbook-backed example JSON")
    few_shot.add_argument("--no-few-shot", action="store_true", help="Use only the synthetic examples")
    parser.add_argument("--few-shot-k", type=int, default=2, help="Maximum relevant domain examples per clause")
    parser.add_argument("--limit", type=int, help="Maximum number of normative clauses to extract")
    parser.add_argument("--clauses", help="Comma-separated clause IDs, selected independently of the benchmark")
    parser.add_argument("--passes", type=int, default=1)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--clause-workers", type=int, default=4, help="Concurrent clauses; scheduling does not invalidate existing checkpoints")
    parser.add_argument("--max-char-buffer", type=int, default=12000)
    parser.add_argument("--max-output-tokens", type=int, default=8192)
    parser.add_argument("--include-annexes", action="store_true", help="Retain annex candidates for manual normative-status review")
    parser.add_argument("--dry-run", action="store_true", help="Write a request plan without constructing an API client")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Docling -> clauses -> LangExtract -> source-grounded requirements")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Check the active Python environment and GPU without API calls")
    rules = commands.add_parser("strength-rules", help="Read and export the six categories from the local PPTX; no API calls")
    rules.add_argument("--guide", type=Path, default=Path(DEFAULT_STRENGTH_GUIDE))
    rules.add_argument("--out", type=Path, default=Path("runs/strength_rules.json"))
    examples = commands.add_parser("build-examples", help="Author curated workbook/PDF few-shot pairs locally; no API calls")
    examples.add_argument("--workbook", type=Path, default=DEFAULT_WORKBOOK)
    examples.add_argument("--prepared", type=Path, default=Path("runs/iatf/prepared"))
    examples.add_argument("--strength-guide", default=DEFAULT_STRENGTH_GUIDE)
    examples.add_argument("--out", type=Path, default=Path(DEFAULT_FEW_SHOT_PROFILE))
    merge = commands.add_parser("merge-retries", help="Merge successful larger-output retries locally; no API calls")
    merge.add_argument("--run", type=Path, required=True)
    merge.add_argument("--prepared", type=Path, default=Path("runs/iatf/prepared"))
    merge.add_argument("--retry", type=Path, action="append", required=True)
    export = commands.add_parser("export-json", help="Refresh candidates.json and its HTML view; remove obsolete duplicate exports; no API calls")
    export.add_argument("--run", type=Path, default=DEFAULT_EXTRACTION)
    export.add_argument("--prepared", type=Path, default=Path("runs/iatf/prepared"))
    prepare = commands.add_parser("prepare", help="Convert the PDF locally and reconstruct clauses")
    add_conversion_arguments(prepare)
    prepare.add_argument("--out", type=Path, default=Path("runs/iatf/prepared"))
    prepare.add_argument("--force", action="store_true")
    extract = commands.add_parser("extract", help="Extract prepared clauses using OpenRouter")
    extract.add_argument("--prepared", type=Path, default=Path("runs/iatf/prepared"))
    extract.add_argument("--out", type=Path, default=DEFAULT_EXTRACTION)
    add_extraction_arguments(extract)
    extract.add_argument("--force", action="store_true", help="Re-extract even cached clauses; incurs new API calls")
    run = commands.add_parser("run", help="Prepare and extract in separate subfolders")
    add_conversion_arguments(run)
    add_extraction_arguments(run)
    run.add_argument("--out", type=Path, default=Path("runs/iatf"))
    run.add_argument("--force", action="store_true")
    compare = commands.add_parser("compare", help="Load the held-out workbook for an offline comparison only")
    compare.add_argument("--candidates", "--requirements", dest="requirements", type=Path, default=DEFAULT_EXTRACTION / "candidates.json")
    compare.add_argument("--workbook", type=Path, default=DEFAULT_WORKBOOK)
    compare.add_argument("--out", type=Path, default=Path("runs/iatf/comparison"))
    compare.add_argument("--available-sources", default="S01", help="Comma-separated sources actually extracted; default S01 only")
    compare.add_argument("--expected-count", type=int, default=23)
    compare.add_argument("--few-shot-profile", type=Path, default=Path(DEFAULT_FEW_SHOT_PROFILE), help="Exclude prompt examples and their clause groups from evaluation")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(".env"), override=False)
    except ImportError:
        pass
    args = build_parser().parse_args(argv)
    try:
        if args.command == "doctor":
            result = doctor()
        elif args.command == "strength-rules":
            from .classification import load_strength_rules
            from .storage import write_json
            rules = load_strength_rules(args.guide)
            write_json(args.out, rules.as_dict())
            result = {"categories": len(rules.categories), "source": rules.source, "output": str(args.out)}
        elif args.command == "build-examples":
            from .example_authoring import build_examples
            result = build_examples(args.workbook, args.prepared, args.out, args.strength_guide)
        elif args.command == "merge-retries":
            from .recovery import merge_retries
            result = merge_retries(args.run, args.prepared, args.retry)
        elif args.command == "export-json":
            from .json_export import export_saved_run
            result = export_saved_run(args.run, args.prepared)
        elif args.command == "compare":
            # The workbook reader is imported ONLY for this explicit command.
            from .evaluation import compare
            result = compare(args.requirements, args.workbook, args.out,
                             available_sources=set(args.available_sources.split(",")), expected_count=args.expected_count,
                             few_shot_profile=args.few_shot_profile)
        else:
            if args.command in {"prepare", "run"}:
                from .conversion import prepare_pdf
                prepared = args.out if args.command == "prepare" else args.out / "prepared"
                result = prepare_pdf(args.pdf, prepared, device=args.device, pages=args.pages, ocr=args.ocr,
                                     force=args.force, cache_dir=args.cache_dir)
            else:
                prepared = args.prepared
            if args.command in {"extract", "run"}:
                from .extraction import run_extraction
                settings = ExtractionSettings.from_environment(
                    model=args.model, base_url=args.base_url, passes=args.passes, workers=args.workers,
                    max_char_buffer=args.max_char_buffer, max_output_tokens=args.max_output_tokens,
                    strength_guide=args.strength_guide,
                    few_shot_profile="" if args.no_few_shot else args.few_shot_profile,
                    few_shot_k=args.few_shot_k,
                )
                result = run_extraction(
                    prepared, args.out / "few-shot-extraction" if args.command == "run" else args.out, settings,
                    dry_run=args.dry_run, limit=args.limit,
                    clause_ids=[s.strip() for s in args.clauses.split(",")] if args.clauses else None,
                    include_annexes=args.include_annexes, force=args.force,
                    clause_workers=args.clause_workers,
                )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("status") == "failed" else 0
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Pipeline failed ({type(exc).__name__}). Check package versions, model availability and local cache access.", file=sys.stderr)
        return 1

