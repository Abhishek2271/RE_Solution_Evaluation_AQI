"""LangExtract runner. Reads curated few-shot JSON, never the source workbook."""

from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from importlib.metadata import version
from pathlib import Path
from typing import Callable
from types import SimpleNamespace

from .classification import StrengthRules, load_strength_rules, validate_classification
from .few_shot import FewShotProfile, load_few_shot_profile
from .prompts import ATTRIBUTES, EXAMPLES, PROMPT_VERSION, build_prompt, langextract_examples
from .segmentation import evidence_locations
from .settings import ExtractionSettings
from .storage import digest, file_hash, read_json, read_jsonl, utc_now, write_json

CLASSES = {"requirement": {"shall", "shall_not"}, "recommendation": {"should", "should_not"}, "permission": {"may"},
           "context_dependent_requirement": {"context_dependent"}, "informative_statement": {"can"}}
EXTRACTION_VERSION = "5"
VALIDATION_VERSION = "2"


def whitespace_matches(quote: str, text: str) -> list[tuple[int, int]]:
    """Locate the same characters allowing only differences between whitespace runs."""
    if not isinstance(quote, str) or not quote.strip():
        return []
    pattern = r"\s+".join(re.escape(token) for token in quote.split())
    return [(match.start(), match.end()) for match in re.finditer(pattern, text)]


def make_extractor(settings: ExtractionSettings, rules: StrengthRules | None = None,
                   profile: FewShotProfile | None = None) -> Callable:
    rules = rules or load_strength_rules(settings.strength_guide)
    profile = profile if profile is not None else load_few_shot_profile(settings.few_shot_profile, rules)
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise ValueError("Set OPENROUTER_API_KEY in your shell or local .env before extraction.")
    import langextract as lx
    from langextract.factory import ModelConfig

    # Explicit provider selection is essential for qwen/... model identifiers.
    config = ModelConfig(model_id=settings.model, provider="OpenAILanguageModel", provider_kwargs={
        "api_key": key, "base_url": settings.base_url, "temperature": settings.temperature,
        "max_workers": settings.workers, "max_output_tokens": settings.max_output_tokens,
    })
    def extract(clause: dict):
        selected_examples = profile.selection(clause, settings.few_shot_k)
        examples = langextract_examples(lx, EXAMPLES + [item["data"] for item in selected_examples])
        context = "\n".join([*clause["parent_headings"], f"{clause['clause_id']} {clause['heading']}"])
        result = lx.extract(
            text_or_documents=clause["text"], prompt_description=build_prompt(rules),
            examples=examples, config=config, additional_context=context,
            max_char_buffer=settings.max_char_buffer, extraction_passes=settings.passes,
            max_workers=settings.workers, batch_length=settings.workers,
            use_schema_constraints=True, fence_output=False,
            resolver_params={"suppress_parse_errors": False, "enable_fuzzy_alignment": False},
            show_progress=False, debug=False,
        )
        return result.extractions or []

    return extract


def normalize_extraction(extraction, clause: dict, source_sha256: str, rules: StrengthRules | None = None) -> dict:
    rules = rules or load_strength_rules()
    attrs = extraction.attributes or {}
    attrs = {str(k): v for k, v in attrs.items()}
    errors = []
    for name in ATTRIBUTES:
        if not isinstance(attrs.get(name), str):
            errors.append(f"missing_or_non_string_attribute:{name}")
    for name in ("action", "paraphrase"):
        if not attrs.get(name):
            errors.append(f"empty_attribute:{name}")
    kind = extraction.extraction_class
    if kind not in CLASSES or attrs.get("modality") not in CLASSES.get(kind, set()):
        errors.append("invalid_class_or_modality")
    quote = extraction.extraction_text
    model_quote = quote
    interval = extraction.char_interval
    start, end = (interval.start_pos, interval.end_pos) if interval is not None else (None, None)
    alignment_method = "langextract"
    grounded = isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(clause["text"])
    grounded = grounded and clause["text"][start:end] == quote
    if not grounded and isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(clause["text"]):
        source_quote = clause["text"][start:end]
        if isinstance(quote, str) and " ".join(source_quote.split()) == " ".join(quote.split()):
            quote, grounded = source_quote, True
            alignment_method = "source_span_whitespace_normalized"
    if not grounded and isinstance(quote, str) and quote:
        # LangExtract may not assign an overlapping second duty the same span.
        # An unambiguous verbatim occurrence is sufficient to recover provenance.
        first = clause["text"].find(quote)
        if first >= 0 and clause["text"].find(quote, first + 1) < 0:
            start, end = first, first + len(quote)
            grounded = True
            alignment_method = "unique_exact_quote"
        elif first < 0:
            matches = whitespace_matches(quote, clause["text"])
            if len(matches) == 1:
                start, end = matches[0]
                quote, grounded = clause["text"][start:end], True
                alignment_method = "unique_whitespace_normalized_quote"
    if not grounded:
        errors.append("evidence_not_exactly_aligned")
    context_quote = attrs.get("context_quote", "")
    model_context_quote = context_quote
    context_interval = None
    if isinstance(context_quote, str) and context_quote:
        occurrences = whitespace_matches(context_quote, clause["text"])
        if len(occurrences) != 1:
            errors.append("context_quote_missing_or_ambiguous")
        else:
            context_interval = occurrences[0]
            context_quote = clause["text"][context_interval[0]:context_interval[1]]
            attrs["context_quote"] = context_quote
    classification, classification_errors = validate_classification(attrs, kind, quote, context_quote, rules)
    errors.extend(classification_errors)
    locations = evidence_locations(clause, start, end) if grounded else []
    context_locations = evidence_locations(clause, *context_interval) if context_interval else []
    if grounded and not locations:
        errors.append("missing_pdf_provenance")
    if context_interval and not context_locations:
        errors.append("missing_context_pdf_provenance")
    if clause["role"] == "annex_review":
        errors.append("annex_normative_status_needs_review")
    signature = {"clause_uid": clause["clause_uid"], "start": start, "end": end,
                 "class": kind, "attributes": attrs}
    return {
        "requirement_id": "R-" + digest(signature)[:16], "document_id": clause["document_id"],
        "source_sha256": source_sha256, "clause_id": clause["clause_id"], "clause_uid": clause["clause_uid"],
        "clause_heading": clause["heading"], "extraction_class": kind, "evidence_text": quote,
        "model_evidence_text": model_quote, "model_context_quote": model_context_quote,
        "validation_version": VALIDATION_VERSION,
        "char_start": start, "char_end": end,
        "alignment_status": getattr(extraction.alignment_status, "value", extraction.alignment_status),
        "alignment_method": alignment_method,
        "locations": locations, "context_locations": context_locations,
        "pdf_pages": sorted({p["pdf_page"] for p in locations + context_locations}),
        "attributes": attrs, **classification, "validation_errors": errors,
        "review_status": "needs_review" if errors or classification["classification_review_required"] else "unreviewed",
        "applicability_status": "not_assessed",
    }


def revalidate_records(records: list[dict], clause: dict, source_sha256: str, rules: StrengthRules) -> list[dict]:
    result = []
    for record in records:
        attrs = dict(record["attributes"])
        attrs["context_quote"] = record.get("model_context_quote", attrs.get("context_quote", ""))
        start, end = record.get("char_start"), record.get("char_end")
        extraction = SimpleNamespace(
            extraction_class=record["extraction_class"], extraction_text=record.get("model_evidence_text", record["evidence_text"]),
            attributes=attrs, alignment_status=record.get("alignment_status"),
            char_interval=SimpleNamespace(start_pos=start, end_pos=end) if isinstance(start, int) and isinstance(end, int) else None,
        )
        updated = normalize_extraction(extraction, clause, source_sha256, rules)
        if record.get("inference_recovery"):
            updated["inference_recovery"] = record["inference_recovery"]
        result.append(updated)
    return list({item["requirement_id"]: item for item in result}.values())


def run_extraction(prepared: Path, out: Path, settings: ExtractionSettings, *, dry_run: bool = False,
                   limit: int | None = None, clause_ids: list[str] | None = None,
                   include_annexes: bool = False, force: bool = False, extractor: Callable | None = None,
                   clause_workers: int = 4) -> dict:
    if limit is not None and limit < 1:
        raise ValueError("--limit must be positive.")
    if clause_workers < 1:
        raise ValueError("--clause-workers must be positive.")
    if prepared.resolve() == out.resolve():
        raise ValueError("Extraction output must be separate from prepared artifacts.")
    rules = load_strength_rules(settings.strength_guide)
    profile = load_few_shot_profile(settings.few_shot_profile, rules)
    prompt = build_prompt(rules)
    manifest = read_json(prepared / "manifest.json")
    for name, expected_hash in manifest["artifact_hashes"].items():
        if file_hash(prepared / name) != expected_hash:
            raise ValueError(f"Prepared artifact changed: {name}. Re-run prepare.")
    all_clauses = read_jsonl(prepared / "clauses.jsonl")
    roles = {"normative", "annex_review"} if include_annexes else {"normative"}
    excluded = [{"clause_id": c["clause_id"], "reason": c.get("content_kind", "substantive")}
                for c in all_clauses if c["role"] in roles and c.get("content_kind") in {"reference_only", "heading_only"}]
    clauses = [c for c in all_clauses if c["role"] in roles and c.get("content_kind", "substantive") == "substantive"]
    if clause_ids:
        wanted = set(clause_ids)
        clauses = [c for c in clauses if c["clause_id"] in wanted]
        missing = wanted - {c["clause_id"] for c in clauses}
        if missing:
            raise ValueError(f"Selected clauses not found in extraction scope: {', '.join(sorted(missing))}")
    if limit:
        clauses = clauses[:limit]
    if not clauses:
        raise ValueError("No clauses selected. Inspect coverage.json or adjust --pages/--clauses.")
    selected_ids = [c["clause_id"] for c in clauses]
    duplicates = {i for i in selected_ids if selected_ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"Ambiguous duplicate clause IDs {sorted(duplicates)}. Inspect segmentation before extraction.")
    example_selection = [{"clause_uid": c["clause_uid"], "clause_id": c["clause_id"],
                          "example_ids": [item["example_id"] for item in profile.selection(c, settings.few_shot_k)]}
                         for c in clauses]
    config = {"prepared_fingerprint": manifest["fingerprint"], "settings": settings.public_dict(),
              "prompt_version": PROMPT_VERSION, "prompt_hash": digest({"prompt": prompt, "examples": EXAMPLES}),
              "strength_rules": rules.as_dict(),
              "few_shot_profile": profile.public_metadata(), "few_shot_selection": example_selection,
              "langextract_version": version("langextract"), "selected_clause_uids": [c["clause_uid"] for c in clauses],
              "include_annexes": include_annexes, "extraction_version": EXTRACTION_VERSION}
    fingerprint = digest(config)
    out.mkdir(parents=True, exist_ok=True)
    plan = {
        "created_at": utc_now(), "fingerprint": fingerprint, "config": config,
        "selected_clauses": selected_ids, "selected_characters": sum(len(c["text"]) for c in clauses),
        "excluded_non_substantive_clauses": excluded,
        "benchmark_data_loaded": bool(profile.examples), "benchmark_workbook_opened": False,
        "held_out_reference_data_loaded": False, "dry_run": dry_run,
        "prompt_preview": prompt, "synthetic_examples": EXAMPLES,
        "domain_examples": profile.examples, "few_shot_selection": example_selection,
        "scope": "selected clauses only; not an exhaustive standard" if limit or clause_ids else "all prepared normative clauses",
    }
    progress_path = out / "run.json"
    if progress_path.exists() and not force and read_json(progress_path).get("fingerprint") != fingerprint:
        raise ValueError("Output contains a different extraction run. Choose a new --out or use --force.")
    write_json(out / "request_plan.json", plan)
    if dry_run:
        return {"dry_run": True, "clauses": len(clauses), "characters": plan["selected_characters"], "api_calls": 0,
                "few_shot_pool": len(profile.examples),
                "clauses_with_domain_examples": sum(bool(row["example_ids"]) for row in example_selection),
                "evaluation_excluded_reference_ids": profile.metadata.get("excluded_reference_ids", [])}
    extract = extractor or make_extractor(settings, rules, profile)
    summary = {"fingerprint": fingerprint, "config": config, "started_at": utc_now(), "status": "running",
               "planned_clauses": len(clauses), "completed_clauses": 0, "failed_clauses": [],
               "execution": {"clause_workers": clause_workers},
               "validation_version": VALIDATION_VERSION,
               "benchmark_data_loaded": bool(profile.examples), "benchmark_workbook_opened": False,
               "held_out_reference_data_loaded": False}
    write_json(progress_path, summary)
    def process_clause(index: int, clause: dict) -> tuple[list[dict], dict | None]:
        checkpoint = out / "checkpoints" / (digest(clause["clause_uid"])[:20] + ".json")
        cache_key = digest({"run": fingerprint, "clause_hash": clause["content_hash"]})
        recovery = None
        if checkpoint.exists() and not force and read_json(checkpoint).get("cache_key") == cache_key:
            saved = read_json(checkpoint)
            records = saved["records"]
            if any(record.get("validation_version") != VALIDATION_VERSION for record in records):
                records = revalidate_records(records, clause, manifest["config"]["source_sha256"], rules)
                saved["records"] = records
                write_json(checkpoint, saved)
            recovery = saved.get("recovery")
            print(f"[{index}/{len(clauses)}] {clause['clause_id']}: cached")
        else:
            print(f"[{index}/{len(clauses)}] {clause['clause_id']}: extracting")
            records = [normalize_extraction(e, clause, manifest["config"]["source_sha256"], rules) for e in extract(clause)]
            # Duplicate source spans can represent different atomic duties; only remove identical records.
            records = list({r["requirement_id"]: r for r in records}.values())
            write_json(checkpoint, {"cache_key": cache_key, "records": records})
        return records, recovery

    results: dict[int, list[dict]] = {}
    # Parallelism changes scheduling only, so it is recorded outside the semantic cache fingerprint.
    executor = ThreadPoolExecutor(max_workers=clause_workers)
    pending = {executor.submit(process_clause, index, clause): (index, clause)
               for index, clause in enumerate(clauses, 1)}
    try:
        for future in as_completed(pending):
            index, clause = pending[future]
            try:
                results[index], recovery = future.result()
                if recovery:
                    summary.setdefault("recovered_clauses", []).append(recovery)
                summary["completed_clauses"] += 1
            except Exception as exc:
                # Do not log arbitrary provider exceptions: they may include credentials or document text.
                summary["failed_clauses"].append({"clause_id": clause["clause_id"], "error_type": type(exc).__name__})
            write_json(progress_path, summary)
    except BaseException:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)
    candidates = [record for index in sorted(results) for record in results[index]]
    requirements = [r for r in candidates if r["extraction_class"] == "requirement"
                    and not r["validation_errors"] and not r["classification_review_required"]]
    summary.update({"finished_at": utc_now(), "status": "failed" if summary["failed_clauses"] else "complete",
                    "candidates": len(candidates), "requirements": len(requirements),
                    "flagged_candidates": sum(bool(r["validation_errors"]) for r in candidates),
                    "classification_review_candidates": sum(r["classification_review_required"] for r in candidates),
                    "nonmandatory_candidates": sum(r["extraction_class"] != "requirement" for r in candidates)})
    write_json(progress_path, summary)
    from .reporting import export_register
    export_register(candidates, out, run_metadata=summary, source_manifest=manifest)
    return summary
