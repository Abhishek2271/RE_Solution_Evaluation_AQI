"""Validate prepared sources and freeze clause snapshots without another LLM call."""
from __future__ import annotations

from pathlib import Path
from requirements_extraction_pipeline.storage import digest, file_hash, read_json, read_jsonl, utc_now, write_json
from .matching import body


def snapshot_from_prepared(prepared: Path, version: str | None = None, source_id: str = "S01") -> dict:
    manifest = read_json(prepared / "manifest.json")
    if manifest["config"].get("pages") is not None:
        raise ValueError("Monitoring requires a whole-document conversion; partial pages could produce false removals.")
    if not manifest.get("artifact_hashes"):
        raise ValueError("Prepared manifest is missing artifact hashes.")
    for name, expected in manifest["artifact_hashes"].items():
        path = prepared / name
        if not path.resolve().is_relative_to(prepared.resolve()) or file_hash(path) != expected:
            raise ValueError("Prepared artifact is modified or outside its directory: " + name)
    clauses = read_jsonl(prepared / "clauses.jsonl")
    if not clauses or len(clauses) != manifest["clause_count"]:
        raise ValueError("Prepared clause count is incomplete or empty.")
    ids = [clause["clause_id"] for clause in clauses]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate clause numbers require segmentation review before monitoring.")
    for clause in clauses:
        if clause["document_id"] != manifest["document_id"]:
            raise ValueError("Prepared clauses belong to a different document.")
        expected = digest({"text": clause["text"], "heading": clause["heading"], "parents": clause["parent_headings"]})
        if clause["content_hash"] != expected:
            raise ValueError("Clause content hash mismatch: " + clause["clause_id"])
    coverage = read_json(prepared / "coverage.json")
    return {"schema_version": 1, "source_id": source_id, "source_sha256": manifest["config"]["source_sha256"],
            "document_id": manifest["document_id"], "version": version or Path(manifest["source_path"]).stem,
            "publication_date": None, "effective_date": None, "authenticity_status": "user_supplied; not independently_verified",
            "original_source_path": manifest["source_path"], "prepared_path": str(prepared.resolve()),
            "prepared_fingerprint": manifest["fingerprint"], "conversion_settings": manifest["config"],
            "scope": "whole_prepared_document", "warnings": coverage.get("warnings", []),
            "unassigned_source_blocks": len(coverage.get("unassigned_blocks", [])),
            "clause_count": len(clauses), "clauses": clauses, "clauses_sha256": digest(clauses)}


def save_snapshot(snapshot: dict, path: Path) -> dict:
    if path.exists():
        saved = read_snapshot(path)
        if saved["source_sha256"] != snapshot["source_sha256"] or saved["clauses_sha256"] != snapshot["clauses_sha256"]:
            raise ValueError("Refusing to overwrite a different saved source snapshot.")
        return saved
    write_json(path, {**snapshot, "captured_at": utc_now()})
    return read_snapshot(path)


def read_snapshot(path: Path) -> dict:
    snapshot = read_json(path)
    if digest(snapshot["clauses"]) != snapshot["clauses_sha256"] or len(snapshot["clauses"]) != snapshot["clause_count"]:
        raise ValueError("Saved source snapshot changed: " + str(path))
    return snapshot


def version_metadata(snapshot: dict) -> dict:
    return {k: v for k, v in snapshot.items() if k not in {"clauses"}}
