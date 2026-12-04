"""Portable, ordinary JSON exports of saved extraction results; no model calls."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from .storage import digest, read_json, utc_now, write_json

SCHEMA_VERSION = 3
LEGACY_EXPORTS = ("requirements.json", "requirements.jsonl", "requirements.csv", "register.csv",
                  "candidates.jsonl", "classification_review.jsonl")


def passed_checks(record: dict) -> bool:
    """The explicit boolean is the downstream eligibility gate."""
    return record.get("review", {}).get("passed_automated_checks") is True


def read_candidates(path: Path) -> tuple[dict, list[dict]]:
    data = read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
        raise ValueError("Input must be a candidates.json extraction register with a candidates array.")
    records = data["candidates"]
    identifiers = []
    for record in records:
        identifier = record.get("requirement_id")
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Candidate is missing a requirement ID.")
        identifiers.append(identifier)
        if type(record.get("review", {}).get("passed_automated_checks")) is not bool:
            raise ValueError("Each candidate needs a boolean review.passed_automated_checks.")
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Input contains duplicate requirement IDs.")
    if data.get("record_count", len(records)) != len(records):
        raise ValueError("Input record count does not match its candidates array.")
    return data, records


def failure_reasons(record: dict) -> list[dict]:
    review, classification = record.get("review", {}), record.get("classification", {})
    codes = list(dict.fromkeys(review.get("validation_errors", []) + classification.get("review_reasons", [])))
    cue = classification.get("cue", "")
    explanations = {
        "wording_not_listed_in_strength_guide": f"The wording check did not recognize the cue {cue!r} as a phrase in the strength guide. The classification needs review; this conservative check can flag valid wording.",
        "wording_has_multiple_strength_categories": f"The cue {cue!r} is associated with multiple strength categories in the guide.",
        "context_dependent_requirement": "The obligation depends on context; its binding status needs human review.",
        "classification_cue_not_in_evidence": f"The classification cue {cue!r} was not found in the quoted evidence or inherited context.",
        "unknown_strength_category": "The assigned category is not one of the six categories in the strength guide.",
        "strength_category_conflicts_with_class_or_modality": "The category disagrees with the extraction class or modality.",
        "strength_category_conflicts_with_wording": "The category disagrees with the strength associated with the quoted wording.",
        "missing_classification_reason": "No classification explanation was supplied.",
        "missing_classification_cue": "No source wording was supplied to support the classification.",
        "invalid_class_or_modality": "The extraction class or modality is unsupported or inconsistent.",
        "evidence_not_exactly_aligned": "The evidence quotation could not be aligned exactly to the prepared PDF clause text.",
        "context_quote_missing_or_ambiguous": "The inherited-context quotation is missing from the clause or has multiple possible source matches.",
        "missing_pdf_provenance": "The evidence span has no supporting PDF block location.",
        "missing_context_pdf_provenance": "The inherited-context span has no supporting PDF block location.",
        "annex_normative_status_needs_review": "The statement comes from an annex whose normative status needs human review.",
    }
    for code in codes:
        if code.startswith("missing_or_non_string_attribute:"):
            explanations[code] = "A required extraction attribute is missing or is not text: " + code.split(":", 1)[1] + "."
        elif code.startswith("empty_attribute:"):
            explanations[code] = "A required extraction attribute is empty: " + code.split(":", 1)[1] + "."
    if not codes and (not passed_checks(record) or classification.get("review_required")):
        codes = ["automated_checks_not_passed"]
        explanations[codes[0]] = "This record is marked as failing automated checks; no specific validation code was recorded."
    return [{"code": code, "reason": explanations.get(code, code.replace("_", " ").replace(":", ": ") + ".")}
            for code in codes]


def normalize_candidate(record: dict) -> dict:
    item = deepcopy(record) if "classification" in record and "source" in record else json_record(record)
    item["review"]["failure_reasons"] = failure_reasons(item)
    item["review"]["passed_automated_checks"] = passed_checks(item) and not item["review"]["failure_reasons"]
    return item


def json_record(record: dict) -> dict:
    attrs = record["attributes"]
    result = {
        "requirement_id": record["requirement_id"],
        "text": attrs.get("paraphrase", ""),
        "classification": {
            "extraction_class": record["extraction_class"],
            "category": record.get("strength_category_id", ""),
            "strength": record.get("requirement_strength", ""),
            "requirement_type": record.get("requirement_type", ""),
            "cue": record.get("classification_cue", attrs.get("classification_cue", "")),
            "reason": record.get("classification_reason", attrs.get("classification_reason", "")),
            "review_required": record.get("classification_review_required", False),
            "review_reasons": record.get("classification_review_reasons", []),
        },
        "attributes": {name: attrs.get(name, "") for name in
                       ("actor", "action", "object", "modality", "condition", "exception", "timing")},
        "source": {
            "document_id": record["document_id"], "document_sha256": record["source_sha256"],
            "clause_id": record["clause_id"], "clause_uid": record["clause_uid"],
            "clause_heading": record["clause_heading"], "pdf_pages": record["pdf_pages"],
            "evidence_text": record["evidence_text"], "context_quote": attrs.get("context_quote", ""),
            "character_interval": {"start": record["char_start"], "end": record["char_end"]},
            "locations": record["locations"], "context_locations": record.get("context_locations", []),
        },
        "review": {
            "status": record["review_status"], "applicability_status": record["applicability_status"],
            "validation_errors": record["validation_errors"],
            "passed_automated_checks": not record["validation_errors"] and not record.get("classification_review_required", False),
        },
        "provenance": {
            "validation_version": record.get("validation_version"),
            "alignment_status": record.get("alignment_status"), "alignment_method": record.get("alignment_method"),
            "classification_rules_sha256": record.get("classification_rules_sha256"),
            "model_evidence_text": record.get("model_evidence_text", record["evidence_text"]),
            "model_context_quote": record.get("model_context_quote", attrs.get("context_quote", "")),
        },
    }
    if record.get("inference_recovery"):
        recovery = record["inference_recovery"]
        result["provenance"]["inference_recovery"] = {
            "retry_fingerprint": recovery["retry_fingerprint"],
            "max_output_tokens": recovery["actual_settings"]["max_output_tokens"],
            "original_error_type": recovery["original_error_type"],
        }
    return result


def export_json_files(records: list[dict], out: Path, *, run_metadata: dict | None = None,
                      source_manifest: dict | None = None) -> dict:
    converted = [normalize_candidate(record) for record in records]
    run = run_metadata or {}
    config = run.get("config", {})
    settings = config.get("settings", {})
    manifest = source_manifest or {}
    source_documents = {r["source"]["document_id"]: {"document_id": r["source"]["document_id"],
                        "sha256": r["source"]["document_sha256"]} for r in converted}
    metadata = {
        "exported_at": utc_now(), "run_fingerprint": run.get("fingerprint"), "run_status": run.get("status"),
        "started_at": run.get("started_at"), "finished_at": run.get("finished_at"),
        "planned_clauses": run.get("planned_clauses"), "completed_clauses": run.get("completed_clauses"),
        "extraction_settings": {name: settings[name] for name in
                                ("model", "base_url", "temperature", "passes", "max_char_buffer", "max_output_tokens")
                                if name in settings},
        "classification_policy": config.get("strength_rules", {}).get("source"),
        "few_shot_profile_sha256": config.get("few_shot_profile", {}).get("profile_sha256"),
        "evaluation_excluded_reference_ids": config.get("few_shot_profile", {}).get("excluded_reference_ids", []),
        "source_documents": list(source_documents.values()),
        "source_file": manifest.get("source_path"),
        "machine_translated_marker_detected": manifest.get("machine_translated_marker_detected"),
        "notes": ["Character intervals are zero-based and end-exclusive in prepared clause text.",
                  "Bounding boxes describe contributing PDF text blocks.",
                  "Passing automated checks does not mean semantic or applicability review is complete."],
    }
    eligible = sum(passed_checks(record) for record in converted)
    write_json(out / "candidates.json", {
        "schema_version": SCHEMA_VERSION, "selection": "all_extracted_statements_including_review_flags",
        "record_count": len(converted), "metadata": metadata, "candidates": converted,
        "eligible_count": eligible, "excluded_count": len(converted) - eligible,
        "downstream_filter": "review.passed_automated_checks == true",
    })
    for name in LEGACY_EXPORTS:
        path = out / name
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file() or path.resolve().parent != out.resolve():
                raise ValueError("Refusing to remove an unexpected legacy export: " + str(path))
            path.unlink()
    return {"candidates": len(converted), "eligible": eligible, "excluded": len(converted) - eligible,
            "files": [str(out / "candidates.json")], "api_calls": 0}


def export_saved_run(run_dir: Path, prepared: Path | None = None) -> dict:
    run = read_json(run_dir / "run.json")
    if run["status"] == "running":
        raise ValueError("Wait for extraction to finish before exporting saved results.")
    manifest = read_json(prepared / "manifest.json") if prepared else None
    if manifest and manifest["fingerprint"] != run["config"]["prepared_fingerprint"]:
        raise ValueError("The prepared source does not match this extraction run.")
    if (run_dir / "candidates.json").exists():
        _, records = read_candidates(run_dir / "candidates.json")
    else:
        records = []
        for uid in run["config"]["selected_clause_uids"]:
            checkpoint = run_dir / "checkpoints" / (digest(uid)[:20] + ".json")
            if checkpoint.exists():
                records.extend(read_json(checkpoint)["records"])
    if len(records) != run["candidates"]:
        raise ValueError("Saved records do not match the extraction run's counts.")
    from .reporting import export_register
    return export_register(records, run_dir, run_metadata=run, source_manifest=manifest)
