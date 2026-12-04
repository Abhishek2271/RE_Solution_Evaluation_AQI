"""Merge successful larger-output retries without repeating successful API calls."""

from __future__ import annotations

from pathlib import Path

from .reporting import export_register
from .classification import load_strength_rules
from .extraction import VALIDATION_VERSION, revalidate_records
from .storage import digest, file_hash, read_json, read_jsonl, utc_now, write_json


def merge_retries(run_dir: Path, prepared: Path, retry_dirs: list[Path]) -> dict:
    base = read_json(run_dir / "run.json")
    if base["status"] == "running":
        raise ValueError("Wait for the main run to finish before merging retries.")
    if digest(base["config"]) != base["fingerprint"]:
        raise ValueError("Main run fingerprint does not match its configuration.")
    manifest = read_json(prepared / "manifest.json")
    if manifest["fingerprint"] != base["config"]["prepared_fingerprint"]:
        raise ValueError("Prepared document differs from the main extraction run.")
    for name, expected in manifest["artifact_hashes"].items():
        if file_hash(prepared / name) != expected:
            raise ValueError(f"Prepared artifact changed: {name}")
    clauses = {c["clause_uid"]: c for c in read_jsonl(prepared / "clauses.jsonl")}
    rules = load_strength_rules(base["config"]["settings"]["strength_guide"])
    if rules.source["sha256"] != base["config"]["strength_rules"]["source"]["sha256"]:
        raise ValueError("Strength guide changed since extraction; cannot silently reclassify this run.")
    selected = base["config"]["selected_clause_uids"]
    failures = {item["clause_id"]: item for item in base["failed_clauses"]}
    recovered = {item["clause_uid"]: item for item in base.get("recovered_clauses", [])}
    pending_writes = []
    for retry_dir in retry_dirs:
        retry = read_json(retry_dir / "run.json")
        if retry["status"] != "complete" or digest(retry["config"]) != retry["fingerprint"]:
            raise ValueError("Retry run is incomplete or its configuration fingerprint changed.")
        settings = retry["config"]["settings"]
        original_settings = base["config"]["settings"]
        if ({k: v for k, v in settings.items() if k != "max_output_tokens"}
                != {k: v for k, v in original_settings.items() if k != "max_output_tokens"}
                or settings["max_output_tokens"] < original_settings["max_output_tokens"]):
            raise ValueError("Retries may only increase the output limit; model, prompts and extraction settings must match.")
        for key, value in base["config"].items():
            if key not in {"settings", "selected_clause_uids", "few_shot_selection"} and retry["config"].get(key) != value:
                raise ValueError(f"Retry configuration differs: {key}")
        original_examples = {item["clause_uid"]: item for item in base["config"]["few_shot_selection"]}
        if any(original_examples.get(item["clause_uid"]) != item for item in retry["config"]["few_shot_selection"]):
            raise ValueError("Retry few-shot selection differs from the main run.")
        for uid in retry["config"]["selected_clause_uids"]:
            if uid not in selected:
                raise ValueError("Retry contains a clause outside the main run.")
            clause = clauses[uid]
            if clause["clause_id"] not in failures and uid not in recovered:
                raise ValueError("Refusing to replace a successful clause with a retry.")
            name = digest(uid)[:20] + ".json"
            checkpoint = read_json(retry_dir / "checkpoints" / name)
            if checkpoint["cache_key"] != digest({"run": retry["fingerprint"], "clause_hash": clause["content_hash"]}):
                raise ValueError("Retry checkpoint does not match the source clause.")
            recovery = {"clause_uid": uid, "clause_id": clause["clause_id"], "retry_directory": str(retry_dir),
                        "retry_fingerprint": retry["fingerprint"], "actual_settings": settings,
                        "original_error_type": failures.get(clause["clause_id"], {}).get("error_type", "previously_recovered")}
            for record in checkpoint["records"]:
                if record["clause_uid"] != uid or record["source_sha256"] != manifest["config"]["source_sha256"]:
                    raise ValueError("Retry record belongs to a different source.")
                record["inference_recovery"] = recovery
            pending_writes.append((name, {"cache_key": digest({"run": base["fingerprint"], "clause_hash": clause["content_hash"]}),
                                         "records": checkpoint["records"], "recovery": recovery}))
            recovered[uid] = recovery
    if not (run_dir / "run.before_recovery.json").exists():
        write_json(run_dir / "run.before_recovery.json", base)
    for name, checkpoint in pending_writes:
        write_json(run_dir / "checkpoints" / name, checkpoint)
    candidates, missing = [], []
    for uid in selected:
        clause = clauses[uid]
        path = run_dir / "checkpoints" / (digest(uid)[:20] + ".json")
        if not path.exists():
            missing.append(failures.get(clause["clause_id"], {"clause_id": clause["clause_id"], "error_type": "MissingCheckpoint"}))
            continue
        checkpoint = read_json(path)
        if checkpoint["cache_key"] != digest({"run": base["fingerprint"], "clause_hash": clause["content_hash"]}):
            raise ValueError("Main checkpoint source/configuration mismatch.")
        checkpoint["records"] = revalidate_records(checkpoint["records"], clause, manifest["config"]["source_sha256"], rules)
        write_json(path, checkpoint)
        candidates.extend(checkpoint["records"])
    requirements = [r for r in candidates if r["extraction_class"] == "requirement"
                    and not r["validation_errors"] and not r["classification_review_required"]]
    base.update({"finished_at": utc_now(), "status": "failed" if missing else "complete", "failed_clauses": missing,
                 "validation_version": VALIDATION_VERSION,
                 "completed_clauses": len(selected) - len(missing), "recovered_clauses": list(recovered.values()),
                 "candidates": len(candidates), "requirements": len(requirements),
                 "flagged_candidates": sum(bool(r["validation_errors"]) for r in candidates),
                 "classification_review_candidates": sum(r["classification_review_required"] for r in candidates),
                 "nonmandatory_candidates": sum(r["extraction_class"] != "requirement" for r in candidates)})
    write_json(run_dir / "run.json", base)
    export_register(candidates, run_dir, run_metadata=base, source_manifest=manifest)
    return {k: v for k, v in base.items() if k != "config"}
