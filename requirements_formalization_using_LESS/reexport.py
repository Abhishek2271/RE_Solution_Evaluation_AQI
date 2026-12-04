"""Offline export of existing inference results with readable vocabulary symbols."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from requirements_extraction_pipeline.storage import digest, file_hash, read_json, utc_now, write_json, write_text

from .grammar import ESS_EXPORT_VERSION, LessValidator, specification
from .provider import FormalizationSettings
from .validation import validate_candidate
from .vocabulary import canonical_phrase, replace_term_ids
from .workflow import DEFAULT_GRAMMAR, DEFAULT_OUT, checkpoint_path, export_results, plan_formalization, validate_saved_run


def reexport_saved_run(out: Path = DEFAULT_OUT, grammar_path: Path = DEFAULT_GRAMMAR) -> dict:
    """Preserve inference provenance and review decisions; make no provider calls."""
    validate_saved_run(out)
    previous = read_json(out / "run.json")
    old_plan = read_json(out / "request_plan.json")
    input_path = Path(old_plan["input"])
    if input_path.name == "requirements.json" and input_path.with_name("candidates.json").is_file():
        input_path = input_path.with_name("candidates.json")
    input_changed = file_hash(input_path) != previous["config"]["input_sha256"]
    settings = FormalizationSettings(**previous["execution"])
    all_records, records, vocabulary, grammar, plan = plan_formalization(
        input_path, grammar_path, out, settings, ids=previous["config"]["selected_requirement_ids"])
    if input_changed and (len(all_records) != len(records)
                          or plan["config"]["input_extraction_fingerprint"] != previous["config"]["input_extraction_fingerprint"]):
        raise ValueError("Changed extraction input requires the complete source snapshot and the same extraction run.")
    if file_hash(grammar_path) != previous["config"]["grammar_source_sha256"]:
        raise ValueError("The supplied grammar changed since inference.")
    old_vocabulary = read_json(out / "vocabulary.json")
    by_identity = {(t["kind"], canonical_phrase(t["definition"])): t for t in vocabulary["terms"]}
    if len(old_vocabulary["terms"]) != len(vocabulary["terms"]):
        raise ValueError("Vocabulary coverage changed; this is not a symbol-only re-export.")
    mapping = {}
    for term in old_vocabulary["terms"]:
        key = (term["kind"], canonical_phrase(term["definition"]))
        if key not in by_identity:
            raise ValueError("Vocabulary meaning changed; re-export would alter a source term.")
        mapping[term["term_id"]] = by_identity[key]["term_id"]
    source_records = {r["requirement_id"]: r for r in records}
    saved = read_json(out / "formalized_requirements.json")["requirements"]
    if [r["requirement_id"] for r in saved] != [r["requirement_id"] for r in records]:
        raise ValueError("Saved result IDs do not match the selected extraction records.")
    validator = LessValidator(grammar, vocabulary)
    results = {}
    removed_labels = 0
    inference_fingerprint = previous.get("inference_run_fingerprint", previous["fingerprint"])
    for old in saved:
        original = source_records[old["requirement_id"]]
        comparable_original = deepcopy(old["original"])
        # JSON export v2 removes a redundant display name, without changing the
        # category, evidence, attributes, IDs or any other requirement fields.
        if input_changed and "label" not in original["classification"]:
            if "label" in comparable_original["classification"]:
                comparable_original["classification"].pop("label")
                removed_labels += 1
        # Export v3 adds explanations without changing the source requirement.
        if not comparable_original.get("review", {}).get("failure_reasons") and original.get("review", {}).get("failure_reasons") == []:
            comparable_original["review"]["failure_reasons"] = []
        if comparable_original != original:
            raise ValueError("A saved original requirement differs from the extraction input.")
        statement = replace_term_ids(old["less"], mapping)
        item = {"requirement_id": old["requirement_id"], "less": statement,
                "notes": old["model_notes"], "unresolved": old["unresolved"]}
        checked = validate_candidate(original, item, validator, vocabulary)
        if bool(checked["validation_errors"]) != bool(old["validation_errors"]):
            raise ValueError("Symbol renaming changed a validation outcome; no artifacts were updated.")
        result = {**deepcopy(old), **checked}
        result["model_less"] = old.get("model_less", old["less"])
        result["inference_fingerprint"] = old.get("inference_fingerprint", inference_fingerprint)
        result["semantic_review_status"] = old["semantic_review_status"]
        results[old["requirement_id"]] = result
    included = [results[r["requirement_id"]] for r in records if not results[r["requirement_id"]]["validation_errors"]]
    validator.parse(specification(vocabulary, included), [r["requirement_id"] for r in included])
    # All statements and the complete document have been checked before mutation.
    summary = deepcopy(previous)
    summary.update({"fingerprint": plan["fingerprint"], "config": plan["config"],
                    "api_calls": 0, "usage": {}, "operation": "offline_reexport",
                    "processing_scope": plan["processing_scope"],
                    "inference_run_fingerprint": inference_fingerprint,
                    "inference_finished_at": previous.get("inference_finished_at", previous.get("finished_at")),
                    "ess_export_version": ESS_EXPORT_VERSION})
    summary.setdefault("reexports", []).append({"at": utc_now(), "from_fingerprint": previous["fingerprint"],
                                                "to_fingerprint": plan["fingerprint"], "api_calls": 0})
    if input_changed:
        summary.setdefault("inference_input_sha256", previous["config"]["input_sha256"])
        summary.setdefault("input_export_refreshes", []).append({
            "at": utc_now(), "previous_input_sha256": previous["config"]["input_sha256"],
            "input_sha256": plan["config"]["input_sha256"], "removed_classification_labels": removed_labels,
            "requirement_fields_unchanged_except_export_metadata": True, "api_calls": 0,
        })
    write_json(out / "vocabulary.json", vocabulary)
    write_text(out / "less.tx", grammar)
    write_json(out / "request_plan.json", plan)
    for identifier, result in results.items():
        write_json(checkpoint_path(out, identifier), {"fingerprint": plan["fingerprint"],
                    "inference_fingerprint": result["inference_fingerprint"],
                    "result_sha256": digest(result), "result": result})
    metadata_path = out / "export_metadata.json"
    previous_mapping = read_json(metadata_path).get("symbol_renaming", {}) if metadata_path.exists() else {}
    combined_mapping = {old: mapping.get(current, current) for old, current in previous_mapping.items()}
    combined_mapping.update({old: new for old, new in mapping.items() if old != new})
    export_results(out, records, results, vocabulary, grammar, summary, symbol_renaming=combined_mapping)
    return {"operation": "offline_reexport", "requirements": len(records), "ess_requirements": len(included),
            "needs_review": len(records) - len(included), "vocabulary_terms": len(vocabulary["terms"]),
            "renamed_symbols": sum(old != new for old, new in mapping.items()), "api_calls": 0,
            "processing_scope": plan["processing_scope"], "metadata_file": str(metadata_path), "semantic_review_status": "unreviewed"}
