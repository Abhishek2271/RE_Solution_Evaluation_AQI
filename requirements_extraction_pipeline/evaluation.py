"""Offline held-out comparison. Never imported by conversion or extraction."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

from .json_export import passed_checks, read_candidates
from .few_shot import clauses_overlap, evaluation_exclusions
from .storage import file_hash, read_json, write_json


def read_benchmark(workbook: Path, *, expected_count: int = 23) -> list[dict]:
    from openpyxl import load_workbook

    book = load_workbook(workbook, read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book.worksheets[1]
        iterator = sheet.iter_rows(values_only=True)
        headers = next(iterator)
        required = {"Requirement ID", "Title", "Atomic / verifiable paraphrase", "Source ID(s)", "Clause / reference"}
        if not required <= set(headers):
            raise ValueError("Second worksheet does not have the expected requirement columns.")
        records = []
        for values in iterator:
            row = dict(zip(headers, values))
            sources = re.findall(r"\bS\d+\b", str(row.get("Source ID(s)") or ""))
            if "S01" not in sources or not row.get("Requirement ID"):
                continue
            reference = str(row.get("Clause / reference") or "")
            records.append({
                "reference_id": str(row["Requirement ID"]), "title": str(row.get("Title") or ""),
                "paraphrase": str(row.get("Atomic / verifiable paraphrase") or ""),
                "source_ids": sources, "reference": reference,
                "clause_ids": re.findall(r"\b\d+(?:\.\d+)+\b", reference),
                "worksheet": sheet.title,
            })
        if len(records) != expected_count:
            raise ValueError(f"Expected {expected_count} IATF reference records, found {len(records)}. Check workbook scope.")
        if len({r["reference_id"] for r in records}) != len(records):
            raise ValueError("Duplicate benchmark requirement IDs.")
        return records
    finally:
        book.close()


def similarity(left: str, right: str) -> float:
    a, b = re.findall(r"\w+", left.lower()), re.findall(r"\w+", right.lower())
    if not a or not b:
        return 0.0
    return round(0.5 * SequenceMatcher(None, a, b).ratio() + 0.5 * len(set(a) & set(b)) / len(set(a) | set(b)), 4)


def compare(requirements_path: Path, workbook: Path, out: Path, *, available_sources: set[str] | None = None,
            expected_count: int = 23, few_shot_profile: Path | None = None) -> dict:
    references = read_benchmark(workbook, expected_count=expected_count)
    _, all_candidates = read_candidates(requirements_path)
    requirements = [record for record in all_candidates if passed_checks(record)]
    available = available_sources or {"S01"}
    # Prefer the profile actually recorded with the extraction, including synthetic-only runs.
    run_path = requirements_path.parent / "run.json"
    profile = None
    if run_path.is_file():
        run_config = read_json(run_path).get("config", {})
        if "few_shot_profile" in run_config:
            profile = run_config["few_shot_profile"]
        elif "prompt_version" in run_config:
            profile = {"excluded_reference_ids": [], "excluded_clause_ids": []}
    if profile is None and few_shot_profile is not None:
        if not few_shot_profile.is_file():
            raise ValueError("Few-shot exclusion profile not found. Supply the profile used for this extraction.")
        profile = read_json(few_shot_profile)
    profile = profile or {}
    if profile.get("source_workbook_sha256") and profile["source_workbook_sha256"] != file_hash(workbook):
        raise ValueError("Comparison workbook differs from the few-shot source workbook. Review the split before evaluating.")
    exclusions = evaluation_exclusions(profile)
    excluded_ids = set(exclusions["excluded_reference_ids"])
    excluded_clauses = exclusions["excluded_clause_ids"]
    rows = []
    for reference in references:
        exclusion = "few_shot_reference" if reference["reference_id"] in excluded_ids else "same_clause_as_few_shot" if any(
            clauses_overlap(c, trained) for c in reference["clause_ids"] for trained in excluded_clauses
        ) else ""
        missing = sorted(set(reference["source_ids"]) - available)
        candidates = [
            r for r in requirements
            if any(r["source"]["clause_id"] == c or r["source"]["clause_id"].startswith(c + ".") for c in reference["clause_ids"])
        ]
        ranked = sorted(candidates, key=lambda r: similarity(reference["paraphrase"], r["text"]), reverse=True)[:3]
        rows.append({
            "reference_id": reference["reference_id"], "title": reference["title"],
            "reference_clause": reference["reference"], "reference_paraphrase": reference["paraphrase"],
            "missing_sources": "; ".join(missing),
            "status": "excluded_from_evaluation" if exclusion else "needs_additional_source" if missing else "candidate_found_for_review" if ranked else "no_candidate_in_supplied_results",
            "evaluation_exclusion_reason": exclusion,
            "candidate_ids": "; ".join(r["requirement_id"] for r in ranked),
            "candidate_paraphrases": " | ".join(r["text"] for r in ranked),
            "ranking_scores": "; ".join(str(similarity(reference["paraphrase"], r["text"])) for r in ranked),
            "review_decision": "", "review_notes": "",
        })
    out.mkdir(parents=True, exist_ok=True)
    summary = {
        "input_register": str(requirements_path.resolve()),
        "input_candidates": len(all_candidates), "eligible_candidates": len(requirements),
        "excluded_failed_checks": len(all_candidates) - len(requirements),
        "reference_records": len(references), "available_sources": sorted(available),
        "evaluation_records": sum(not r["evaluation_exclusion_reason"] for r in rows),
        "excluded_from_evaluation": sum(bool(r["evaluation_exclusion_reason"]) for r in rows),
        "source_eligible_records": sum(not r["missing_sources"] and not r["evaluation_exclusion_reason"] for r in rows),
        "records_needing_additional_sources": sum(bool(r["missing_sources"]) and not r["evaluation_exclusion_reason"] for r in rows),
        "records_with_candidates": sum(bool(r["candidate_ids"]) and not r["evaluation_exclusion_reason"] for r in rows),
        "automatic_accuracy_score": None,
        "notes": [
            "Lexical scores rank candidates only. A human must judge semantic coverage, including split/merged obligations.",
            "A missing candidate can reflect extraction failure, different segmentation, or a deliberately limited run.",
            "This selected sample is not exhaustive. Additional extractions are not automatically false positives.",
            "Few-shot references and all overlapping clause groups are excluded from evaluation, even when a reference was not selected for every input.",
            "Project applicability, suggested evidence and unselected reference paraphrases are not extraction examples.",
        ],
    }
    write_json(out / "comparison.json", {"summary": summary, "comparisons": rows})
    for name in ("comparison.csv", "summary.json", "held_out_reference.jsonl", "excluded_reference.jsonl"):
        legacy = out / name
        if legacy.is_file() and not legacy.is_symlink() and legacy.resolve().parent == out.resolve():
            legacy.unlink()
    return summary
