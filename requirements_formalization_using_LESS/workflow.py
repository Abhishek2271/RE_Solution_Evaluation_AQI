"""Resumable vocabulary -> LESS generation -> validation -> traceable export."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Callable

from requirements_extraction_pipeline.json_export import passed_checks, read_candidates
from requirements_extraction_pipeline.storage import digest, file_hash, read_json, utc_now, write_json, write_text

from .grammar import ESS_EXPORT_VERSION, GRAMMAR_EXTENSION_VERSION, REQUIREMENT_ID, LessValidator, specification, traceable_grammar
from .prompts import PROMPT_VERSION, SYSTEM_PROMPT, messages_for
from .provider import FormalizationSettings, OpenRouterGenerator
from .validation import expanded_statement, validate_candidate
from .vocabulary import build_vocabulary

WORKFLOW_VERSION = "3"
DEFAULT_INPUT = Path("runs/iatf/few-shot-extraction/candidates.json")
DEFAULT_OUT = Path("runs/iatf/less-formalization")
DEFAULT_GRAMMAR = Path(__file__).with_name("less.tx")


def load_requirements(path: Path) -> tuple[dict, list[dict]]:
    data, candidates = read_candidates(path)
    passed = [record for record in candidates if passed_checks(record)]
    records = [record for record in passed
               if record.get("classification", {}).get("extraction_class") == "requirement"
               and record["classification"].get("category") in {"binding_obligation", "prohibition"}]
    supported_ids = {record["requirement_id"] for record in records}
    data = dict(data)
    data["processing_scope"] = {
        "input_candidates": len(candidates), "passed_automated_checks": len(passed),
        "excluded_failed_checks": len(candidates) - len(passed),
        "unsupported_less_modalities": len(passed) - len(records),
        "supported_requirements": len(records),
        "downstream_filter": "review.passed_automated_checks == true",
        "skipped": [{"requirement_id": record["requirement_id"],
                     "reason": "failed_automated_checks" if not passed_checks(record) else "unsupported_less_modality",
                     "details": record.get("review", {}).get("failure_reasons", []) if not passed_checks(record)
                     else "The supplied LESS grammar expresses SHALL/SHALL NOT; this category must retain its own modality.",
                     "category": record.get("classification", {}).get("category")}
                    for record in candidates if record["requirement_id"] not in supported_ids],
    }
    identifiers = []
    for record in records:
        identifier = record.get("requirement_id", "")
        if not isinstance(identifier, str) or not REQUIREMENT_ID.fullmatch(identifier):
            raise ValueError("Input has an unsupported requirement ID.")
        identifiers.append(identifier)
        if not isinstance(record.get("text"), str) or not record["text"].strip():
            raise ValueError(f"Missing NL text: {identifier}")
        attrs = record.get("attributes", {})
        for name in ("actor", "action", "object", "modality", "condition", "exception", "timing"):
            if not isinstance(attrs.get(name), str):
                raise ValueError(f"Missing/non-string extraction attribute {name}: {identifier}")
        classification = record.get("classification", {})
        if (classification.get("extraction_class") != "requirement"
                or classification.get("category") not in {"binding_obligation", "prohibition"}
                or classification.get("review_required", False)):
            raise ValueError("A passed candidate still requires classification review; resolve the inconsistent review flags before LESS generation.")
        expected_modality = "shall_not" if classification["category"] == "prohibition" else "shall"
        if attrs["modality"] != expected_modality:
            raise ValueError("Input modality and strength classification disagree: " + identifier)
        review = record.get("review", {})
        if review.get("validation_errors") or review.get("status") == "rejected":
            raise ValueError("Input contains a rejected requirement or extraction validation error.")
        source = record.get("source", {})
        for name in ("document_id", "document_sha256", "clause_id", "evidence_text"):
            if not isinstance(source.get(name), str) or not source[name].strip():
                raise ValueError(f"Missing source provenance {name}: {identifier}")
        if not isinstance(source.get("pdf_pages"), list) or not isinstance(source.get("character_interval"), dict):
            raise ValueError(f"Missing PDF page/span provenance: {identifier}")
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Input contains duplicate requirement IDs.")
    return data, records


def check_output_location(input_path: Path, grammar_path: Path, out: Path):
    root = out.resolve()
    if input_path.resolve().is_relative_to(root) or grammar_path.resolve().is_relative_to(root):
        raise ValueError("Output must not contain/overwrite the extraction input or supplied LESS grammar.")


def plan_formalization(input_path: Path, grammar_path: Path, out: Path, settings: FormalizationSettings,
                       *, limit: int | None = None, ids: list[str] | None = None) -> tuple:
    check_output_location(input_path, grammar_path, out)
    data, all_records = load_requirements(input_path)
    records = all_records
    if not records:
        raise ValueError("No candidates passed automated checks with a supported LESS modality.")
    if ids:
        wanted = set(ids)
        records = [r for r in records if r["requirement_id"] in wanted]
        if wanted - {r["requirement_id"] for r in records}:
            raise ValueError("One or more selected requirement IDs are absent from the input.")
    if limit is not None:
        if limit < 1:
            raise ValueError("--limit must be positive.")
        records = records[:limit]
    vocabulary = build_vocabulary(all_records, file_hash(input_path))
    grammar = traceable_grammar(grammar_path)
    validator = LessValidator(grammar, vocabulary)
    validator.parse(specification(vocabulary, []), [])
    config = {
        "workflow_version": WORKFLOW_VERSION, "ess_export_version": ESS_EXPORT_VERSION,
        "input_sha256": file_hash(input_path),
        "input_extraction_fingerprint": data.get("metadata", {}).get("run_fingerprint"),
        "eligibility_policy": "passed_automated_checks_true_then_supported_less_modality",
        "vocabulary_fingerprint": vocabulary["fingerprint"], "grammar_source_sha256": file_hash(grammar_path),
        "grammar_sha256": digest(grammar), "grammar_extension": GRAMMAR_EXTENSION_VERSION,
        "prompt_version": PROMPT_VERSION, "prompt_sha256": digest(SYSTEM_PROMPT),
        "settings": settings.semantic_dict(), "textx_version": version("textX"), "openai_version": version("openai"),
        "selected_requirement_ids": [r["requirement_id"] for r in records],
    }
    fingerprint = digest(config)
    plan = {"fingerprint": fingerprint, "created_at": utc_now(), "config": config,
            "input": str(input_path.resolve()), "output": str(out.resolve()),
            "vocabulary_input_requirements": len(all_records), "selected_requirements": len(records),
            "processing_scope": data["processing_scope"],
            "vocabulary_terms": len(vocabulary["terms"]), "system_prompt": SYSTEM_PROMPT,
            "data_sent_to_provider": ["selected requirement text, classification, attributes, source evidence/context,",
                                      "clause ID/heading, relevant frozen vocabulary, synthetic LESS examples"],
            "source_pdf_uploaded": False, "benchmark_workbook_loaded": False,
            "semantic_review_status": "unreviewed"}
    return all_records, records, vocabulary, grammar, plan


def prepare(input_path: Path, grammar_path: Path, out: Path, settings: FormalizationSettings,
            *, limit: int | None = None, ids: list[str] | None = None) -> tuple:
    values = plan_formalization(input_path, grammar_path, out, settings, limit=limit, ids=ids)
    _, _, vocabulary, grammar, plan = values
    for name in ("run.json", "request_plan.json"):
        path = out / name
        if path.exists() and read_json(path).get("fingerprint") != plan["fingerprint"]:
            raise ValueError("Output contains a different formalization run. Choose a new --out directory or reexport saved results.")
    if (out / "vocabulary.json").exists() and read_json(out / "vocabulary.json") != vocabulary:
        raise ValueError("Saved vocabulary was edited. Preserve it and choose a new --out directory.")
    if (out / "less.tx").exists() and (out / "less.tx").read_text(encoding="utf-8") != grammar:
        raise ValueError("Saved grammar was edited. Preserve it and choose a new --out directory.")
    write_json(out / "vocabulary.json", vocabulary)
    write_text(out / "less.tx", grammar)
    write_json(out / "request_plan.json", plan)
    return values


def checkpoint_path(out: Path, identifier: str) -> Path:
    return out / "checkpoints" / (digest(identifier)[:24] + ".json")


def export_results(out: Path, records: list[dict], results: dict[str, dict], vocabulary: dict,
                   grammar: str, summary: dict, *, symbol_renaming: dict | None = None) -> dict:
    ordered = [results[r["requirement_id"]] for r in records]
    included = [r for r in ordered if not r["validation_errors"]]
    ess = specification(vocabulary, included)
    validator = LessValidator(grammar, vocabulary)
    validator.parse(ess, [r["requirement_id"] for r in included])
    write_text(out / "requirements.ess", ess)
    for result in ordered:
        result["expanded_less"] = expanded_statement(result["less"], vocabulary)[0]
        result["included_in_ess"] = not result["validation_errors"]
        result["status"] = "candidate" if result["included_in_ess"] else "needs_review"
    write_json(out / "formalized_requirements.json", {
        "schema_version": 1, "fingerprint": summary["fingerprint"], "record_count": len(ordered),
        "semantic_review_status": "unreviewed", "requirements": ordered})
    write_json(out / "traceability.json", {
        "schema_version": 1, "fingerprint": summary["fingerprint"], "input_sha256": vocabulary["input_sha256"],
        "requirements": [{"requirement_id": r["requirement_id"],
                          "ess_requirement_id": r["requirement_id"] if r["included_in_ess"] else None,
                          "included_in_ess": r["included_in_ess"], "source": r["original"]["source"],
                          "extraction_classification": r["original"]["classification"],
                          "extraction_review": r["original"].get("review", {}),
                          "validation_errors": r["validation_errors"]} for r in ordered]})
    report = {
        "schema_version": 1, "fingerprint": summary["fingerprint"], "input_requirements": len(ordered),
        "ess_requirements": len(included), "excluded_requirements": len(ordered) - len(included),
        "combined_ess_parse": "passed", "ids_preserved": True,
        "semantic_review_status": "unreviewed", "vocabulary_review_status": "unreviewed",
        "limitations": ["Parser/lexical checks do not prove semantic equivalence or applicability.",
                        "Vocabulary definitions are part of each referenced statement's meaning.",
                        "Quoted fragments preserve text but are opaque to logical analysis.",
                        "No compound duties are split automatically; each output retains its input ID."],
        "requirements": [{k: r[k] for k in ("requirement_id", "included_in_ess", "validation_errors", "review_flags",
                                            "field_coverage", "unresolved")} for r in ordered],
    }
    write_json(out / "validation_report.json", report)
    metadata_path = out / "export_metadata.json"
    previous_metadata = read_json(metadata_path) if metadata_path.exists() else {}
    write_json(metadata_path, {
        "schema_version": 1, "ess_export_version": ESS_EXPORT_VERSION, "fingerprint": summary["fingerprint"],
        "exported_at": utc_now(), "semantic_review_status": "unreviewed", "vocabulary_review_status": "unreviewed",
        "vocabulary_file": "vocabulary.json", "traceability_file": "traceability.json",
        "review_register_file": "formalized_requirements.json", "validation_file": "validation_report.json",
        "term_naming": "Unprefixed readable phrases, one declaration per name; no generated suffixes. Hashes, roles and definitions stay in JSON.",
        "inference_run_fingerprint": summary.get("inference_run_fingerprint", summary["fingerprint"]),
        "symbol_renaming": symbol_renaming if symbol_renaming is not None else previous_metadata.get("symbol_renaming", {}),
    })
    provider_failures = sum("provider_or_response_error" in r["validation_errors"] for r in ordered)
    summary.update({"finished_at": utc_now(), "completed_requirements": len(ordered),
                    "ess_requirements": len(included), "needs_review": len(ordered) - len(included),
                    "provider_failed_requirements": provider_failures,
                    "status": "failed" if provider_failures else ("complete" if len(included) == len(ordered) else "complete_with_review"),
                    "semantic_review_status": "unreviewed"})
    artifacts = ["requirements.ess", "less.tx", "vocabulary.json", "formalized_requirements.json",
                 "traceability.json", "validation_report.json", "export_metadata.json"]
    summary["artifact_hashes"] = {name: file_hash(out / name) for name in artifacts}
    write_json(out / "run.json", summary)
    return summary


def run_formalization(input_path: Path = DEFAULT_INPUT, out: Path = DEFAULT_OUT,
                      grammar_path: Path = DEFAULT_GRAMMAR, settings: FormalizationSettings | None = None,
                      *, dry_run: bool = False, vocabulary_only: bool = False,
                      limit: int | None = None, ids: list[str] | None = None,
                      generator: Callable | None = None) -> dict:
    settings = settings or FormalizationSettings.from_environment()
    _, records, vocabulary, grammar, plan = prepare(input_path, grammar_path, out, settings, limit=limit, ids=ids)
    if dry_run or vocabulary_only:
        return {"dry_run": dry_run, "vocabulary_only": vocabulary_only, "api_calls": 0,
                "requirements": len(records), "vocabulary_terms": len(vocabulary["terms"]), "out": str(out), "processing_scope": plan["processing_scope"]}
    results = {}
    pending = []
    fingerprint = plan["fingerprint"]
    for record in records:
        path = checkpoint_path(out, record["requirement_id"])
        saved = read_json(path) if path.exists() else {}
        result = saved.get("result", {})
        if (saved.get("fingerprint") == fingerprint and saved.get("result_sha256") == digest(result)
                and result.get("original") == record and not result.get("validation_errors", ["missing"])):
            results[record["requirement_id"]] = result
        else:
            pending.append(record)
    previous = read_json(out / "run.json") if (out / "run.json").exists() else {}
    started = utc_now()
    summary = {"fingerprint": fingerprint, "config": plan["config"], "started_at": started, "status": "running",
               "first_started_at": previous.get("first_started_at", previous.get("started_at", started)),
               "planned_requirements": len(records), "completed_requirements": len(results),
               "processing_scope": plan["processing_scope"],
               "cached_requirements": len(results), "vocabulary_terms": len(vocabulary["terms"]),
               "execution": asdict(settings), "api_calls": 0, "usage": {}, "provider_errors": [],
               "lifetime_api_calls": previous.get("lifetime_api_calls", previous.get("api_calls", 0)),
               "lifetime_usage": previous.get("lifetime_usage", previous.get("usage", {}))}
    # Credentials never enter settings, prompts, checkpoints, or reports.
    write_json(out / "run.json", summary)
    owned_client = OpenRouterGenerator(settings) if pending and generator is None else None
    generate = generator or owned_client
    local = threading.local()

    def process_batch(batch: list[dict]) -> tuple:
        if not hasattr(local, "validator"):
            local.validator = LessValidator(grammar, vocabulary)
        remaining = batch
        final = {}
        feedback = None
        calls, usage, provider_errors = 0, {}, []
        for attempt in range(settings.repair_attempts + 1):
            if not remaining:
                break
            calls += 1
            try:
                response = generate(messages_for(remaining, vocabulary, feedback))
                for key, value in response.get("usage", {}).items():
                    if isinstance(value, int):
                        usage[key] = usage.get(key, 0) + value
                items = response.get("requirements")
                if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                    raise ValueError("Invalid response contract")
                returned_ids = [item.get("requirement_id") for item in items]
                wanted = {r["requirement_id"] for r in remaining}
                if any(not isinstance(i, str) for i in returned_ids) or len(set(returned_ids)) != len(returned_ids):
                    raise ValueError("Invalid response identifiers")
                if set(returned_ids) - wanted:
                    raise ValueError("Unexpected response identifiers")
                indexed = {item["requirement_id"]: item for item in items}
                for record in remaining:
                    item = indexed.get(record["requirement_id"], {})
                    result = validate_candidate(record, item, local.validator, vocabulary)
                    result["attempts"] = attempt + 1
                    result["response_model"] = response.get("response_model", settings.model)
                    final[record["requirement_id"]] = result
            except Exception as exc:
                provider_errors.append({"attempt": attempt + 1, "error_type": type(exc).__name__})
                for record in remaining:
                    old = final.get(record["requirement_id"])
                    if old is None:
                        old = validate_candidate(record, {}, local.validator, vocabulary)
                        old["attempts"] = attempt + 1
                    old["validation_errors"] = sorted(set(old["validation_errors"] + ["provider_or_response_error"]))
                    final[record["requirement_id"]] = old
            remaining = [r for r in remaining if final[r["requirement_id"]]["validation_errors"]]
            feedback = {r["requirement_id"]: {
                "previous_less": final[r["requirement_id"]]["less"],
                "errors": final[r["requirement_id"]]["validation_errors"],
                "field_coverage": final[r["requirement_id"]]["field_coverage"],
            } for r in remaining}
            # Persist partial successes immediately, even if another request later fails.
            for record in batch:
                result = final.get(record["requirement_id"])
                if result:
                    write_json(checkpoint_path(out, record["requirement_id"]), {
                        "fingerprint": fingerprint, "result_sha256": digest(result), "result": result})
        return final, calls, usage, provider_errors

    batches = [pending[i:i + settings.batch_size] for i in range(0, len(pending), settings.batch_size)]
    try:
        with ThreadPoolExecutor(max_workers=settings.workers) as executor:
            futures = {executor.submit(process_batch, batch): batch for batch in batches}
            for index, future in enumerate(as_completed(futures), 1):
                final, calls, usage, provider_errors = future.result()
                results.update(final)
                summary["api_calls"] += calls
                summary["lifetime_api_calls"] += calls
                summary["provider_errors"].extend(provider_errors)
                for key, value in usage.items():
                    summary["usage"][key] = summary["usage"].get(key, 0) + value
                    summary["lifetime_usage"][key] = summary["lifetime_usage"].get(key, 0) + value
                summary["completed_requirements"] = len(results)
                write_json(out / "run.json", summary)
                print(f"[{index}/{len(batches)} batches] {len(results)}/{len(records)} requirements processed", flush=True)
    finally:
        if owned_client:
            owned_client.close()
    return export_results(out, records, results, vocabulary, grammar, summary)


def validate_saved_run(out: Path) -> dict:
    run = read_json(out / "run.json")
    if run.get("status") == "running":
        raise ValueError("Formalization is still running or was interrupted. Resume it before validation.")
    for name, expected in run["artifact_hashes"].items():
        if file_hash(out / name) != expected:
            raise ValueError("Saved artifact changed: " + name)
    vocabulary = read_json(out / "vocabulary.json")
    traceability = read_json(out / "traceability.json")["requirements"]
    ids = [r["ess_requirement_id"] for r in traceability if r["included_in_ess"]]
    if len(traceability) != run["planned_requirements"]:
        raise ValueError("Traceability coverage does not match the run.")
    LessValidator((out / "less.tx").read_text(encoding="utf-8"), vocabulary).parse(
        (out / "requirements.ess").read_text(encoding="utf-8"), ids)
    return {"combined_ess_parse": "passed", "requirements": len(ids), "traceability_records": len(traceability),
            "artifact_hashes": "passed", "semantic_review_status": "unreviewed", "api_calls": 0}
