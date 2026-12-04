"""Freeze a baseline, compare revisions, and poll a local PDF updates folder."""
from __future__ import annotations

import html
import os
import shutil
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from requirements_extraction_pipeline.json_export import passed_checks, read_candidates
from requirements_extraction_pipeline.storage import digest, file_hash, read_json, utc_now, write_json, write_text
from .context import annotate_impacts, load_context
from .matching import MATCHING_VERSION, align_clauses
from .reports import export_report
from .sources import read_snapshot, save_snapshot, snapshot_from_prepared, version_metadata

DEFAULT_RUN = Path("runs/iatf/monitoring")
DEFAULT_PREPARED = Path("runs/iatf/prepared")
DEFAULT_CANDIDATES = Path("runs/iatf/few-shot-extraction/candidates.json")
DEFAULT_WORKBOOK = Path("../Solution_Quality_Requirements_Management_E100_EN.xlsx")
DEFAULT_INCOMING = Path("source/iatf-updates")
MONITOR_VERSION = "1"


@contextmanager
def run_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    path = root / ".monitor.lock"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise ValueError("Another monitoring command holds " + str(path) + ". If interrupted, verify no process is running before removing the stale lock.") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(str(os.getpid()))
        yield
    finally:
        path.unlink(missing_ok=True)


def build_report(previous: dict, current: dict, candidates_path: Path, *, workbook: Path | None = None,
                 clause_map: dict | None = None, excel: bool = True, allow_structural_change: bool = False) -> dict:
    if previous["source_id"] != current["source_id"]:
        raise ValueError("Compare revisions of the same source ID, not different standards or addenda.")
    _, all_records = read_candidates(candidates_path)
    requirements = [record for record in all_records if passed_checks(record)]
    known_clauses = {c["clause_id"] for c in previous["clauses"]}
    for record in requirements:
        source = record["source"]
        if source["document_sha256"] != previous["source_sha256"] or source["clause_id"] not in known_clauses:
            raise ValueError("Passed requirement source does not match the baseline PDF and clauses: " + record["requirement_id"])
    context = load_context(workbook, previous["source_id"])
    config = {"monitor_version": MONITOR_VERSION, "matching_version": MATCHING_VERSION,
              "previous_pdf_sha256": previous["source_sha256"], "current_pdf_sha256": current["source_sha256"],
              "previous_clauses_sha256": previous["clauses_sha256"], "current_clauses_sha256": current["clauses_sha256"],
              "previous_version": previous["version"], "current_version": current["version"],
              "candidates_sha256": file_hash(candidates_path), "workbook_sha256": context["workbook_sha256"],
              "source_id": previous["source_id"], "clause_map": clause_map or {}, "excel_export": excel,
              "allow_structural_change": allow_structural_change}
    fingerprint = digest(config)
    rows = align_clauses(previous["clauses"], current["clauses"], clause_map)
    matched = sum(row["before"] is not None and row["after"] is not None for row in rows)
    low_overlap = matched / max(len(previous["clauses"]), len(current["clauses"]), 1) < 0.5
    if low_overlap and not allow_structural_change:
        raise ValueError("Less than half the clauses align. Check for an unrelated PDF, partial conversion, addendum or major restructuring; review before using --allow-structural-change.")
    number = 0
    for row in rows:
        if row["change_type"] != "unchanged":
            number += 1
            row["change_id"] = f"CH-{fingerprint[:8]}-{number:03d}"
    impacts = annotate_impacts(rows, requirements, context, previous["source_id"], previous["clauses"])
    counts = Counter(row["change_type"] for row in rows)
    warnings = list(dict.fromkeys(previous.get("warnings", []) + current.get("warnings", [])))
    if previous["unassigned_source_blocks"] or current["unassigned_source_blocks"]:
        warnings.append("Text outside numbered clauses is not compared; review document-wide/front-matter changes separately.")
    if previous["conversion_settings"] != current["conversion_settings"]:
        # Source hashes necessarily differ for a new edition; compare conversion options only.
        old_options = {k: v for k, v in previous["conversion_settings"].items() if k != "source_sha256"}
        new_options = {k: v for k, v in current["conversion_settings"].items() if k != "source_sha256"}
        if old_options != new_options:
            warnings.append("Conversion settings or parser versions differ; apparent changes may be conversion artifacts.")
    if previous["source_sha256"] == current["source_sha256"] and previous["clauses_sha256"] != current["clauses_sha256"]:
        warnings.append("The PDF bytes are identical but prepared clauses differ. These are conversion differences, not evidence of a publisher revision.")
    if low_overlap:
        warnings.append("Large structural differences were explicitly allowed; alignment and apparent removals need review.")
    old_to_new = {row["before"]["clause_id"]: row["after"]["clause_id"] for row in rows if row["before"] and row["after"]}
    extraction = {row["after"]["clause_id"] for row in rows if row["after"] and row["change_type"] in {"added", "modified", "renumbered_and_modified"}
                  and row["after"]["role"] == "normative" and row["after"]["content_kind"] == "substantive"}
    substantive_changes = {row["change_id"] for row in rows if row["change_type"] in {"added", "modified", "removed", "renumbered_and_modified"}}
    for item in impacts:
        if set(item["change_ids"]) & substantive_changes and item["source_clause_id"] in old_to_new:
            extraction.add(old_to_new[item["source_clause_id"]])
    return {"schema_version": 1, "fingerprint": fingerprint, "config": config, "created_at": utc_now(),
        "previous": version_metadata(previous), "current": version_metadata(current),
        "input_register": str(candidates_path.resolve()), "input_filter": {"rule": "review.passed_automated_checks == true",
            "total_candidates": len(all_records), "passed_candidates": len(requirements), "excluded_failed_checks": len(all_records) - len(requirements)},
        "workbook_context": {k: v for k, v in context.items() if k not in {"references", "change_columns"}},
        "summary": {"previous_clauses": len(previous["clauses"]), "current_clauses": len(current["clauses"]),
            "source_changes": sum(v for k, v in counts.items() if k not in {"unchanged", "formatting_only"}),
            "formatting_only": counts["formatting_only"], "unchanged": counts["unchanged"], "by_type": dict(counts),
            "potentially_affected_requirements": len(impacts)},
        "clauses": rows, "requirement_impacts": impacts, "warnings": warnings, "excel_export": excel,
        "next_steps": {"status": "proposals_only; not_executed", "all_retained_requirements_need_source_version_provenance_refresh": previous["source_sha256"] != current["source_sha256"], "clauses_for_extraction_review": sorted(extraction),
            "removed_clauses_for_retirement_review": [r["before"]["clause_id"] for r in rows if r["change_type"] == "removed"],
            "renumbered_clauses_for_traceability_refresh": [{"before": r["before"]["clause_id"], "after": r["after"]["clause_id"]} for r in rows if r["change_type"].startswith("renumbered")],
            "note": "Review alignment/context first. New requirement extraction and LESS generation have not been run; existing IDs and files were not changed."},
        "approval_status": "proposed; not approved", "verification_execution": "not_performed", "api_calls": 0}


def write_comparison(report: dict, out: Path) -> dict:
    existing = out / "changes.json"
    if existing.exists():
        saved = read_json(existing)
        if saved["fingerprint"] != report["fingerprint"]:
            raise ValueError("Comparison output contains another run; choose a new --out directory.")
        expected = ["review.html"] + (["changes.xlsx"] if report["excel_export"] else [])
        if not all((out / name).is_file() for name in expected):
            raise ValueError("Saved report views are missing. Preserve existing reviews and choose a new --out directory.")
        return {"cached": True, "report": str(existing.resolve()), "summary": saved["summary"], "api_calls": 0}
    export_report(report, out)
    return {"cached": False, "report": str(existing.resolve()), "summary": report["summary"], "api_calls": 0}


def compare_prepared(old: Path, new: Path, candidates: Path, out: Path, *, workbook: Path | None = None,
                     previous_version: str | None = None, current_version: str | None = None, source_id="S01", **kwargs):
    for source in (old, new, candidates):
        if source.resolve().is_relative_to(out.resolve()):
            raise ValueError("Comparison output must not contain or overwrite an input.")
    previous = snapshot_from_prepared(old, previous_version, source_id)
    current = snapshot_from_prepared(new, current_version, source_id)
    return write_comparison(build_report(previous, current, candidates, workbook=workbook, **kwargs), out)


def archive_pdf(pdf: Path, target: Path, expected: str):
    if target.exists():
        if file_hash(target) != expected:
            raise ValueError("Archived PDF was modified: " + str(target))
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name("source.pdf.tmp")
    shutil.copyfile(pdf, temporary)
    if file_hash(temporary) != expected:
        temporary.unlink()
        raise ValueError("PDF changed while being copied; wait for the file transfer to finish.")
    temporary.replace(target)


def _load_state(root: Path):
    state = read_json(root / "monitor.json")
    snapshot_path = Path(state["baseline_snapshot"])
    if file_hash(snapshot_path) != state["baseline_snapshot_sha256"]:
        raise ValueError("Baseline snapshot changed; monitoring requires an intact baseline.")
    baseline = read_snapshot(snapshot_path)
    if file_hash(Path(baseline["archived_source_path"])) != baseline["source_sha256"]:
        raise ValueError("Archived baseline PDF changed.")
    return state, baseline


def initialize(prepared=DEFAULT_PREPARED, candidates=DEFAULT_CANDIDATES, out=DEFAULT_RUN, *, workbook=DEFAULT_WORKBOOK,
               incoming=DEFAULT_INCOMING, source_id="S01", version=None, excel=True):
    prepared, candidates, out = Path(prepared), Path(candidates), Path(out)
    with run_lock(out):
        if (out / "monitor.json").exists():
            raise ValueError("A monitor already exists here. Use status/check/scan or choose a new --out.")
        baseline = snapshot_from_prepared(prepared, version, source_id)
        report = build_report(baseline, baseline, candidates, workbook=workbook, excel=excel)
        pdf = Path(baseline["original_source_path"])
        if not pdf.is_file() or file_hash(pdf) != baseline["source_sha256"]:
            raise ValueError("Baseline source PDF is missing or differs from the prepared document.")
        archive = out.resolve() / "versions" / baseline["source_sha256"] / "source.pdf"
        archive_pdf(pdf, archive, baseline["source_sha256"])
        baseline["archived_source_path"] = str(archive)
        snapshot_path = archive.with_name("snapshot.json")
        save_snapshot(baseline, snapshot_path)
        comparison = out.resolve() / "comparisons" / report["fingerprint"][:20]
        report["previous"]["archived_source_path"] = report["current"]["archived_source_path"] = str(archive)
        result = write_comparison(report, comparison)
        incoming = Path(incoming).resolve()
        incoming.mkdir(parents=True, exist_ok=True)
        state = {"schema_version": 1, "monitor_version": MONITOR_VERSION, "created_at": utc_now(), "source_id": source_id,
            "baseline_snapshot": str(snapshot_path), "baseline_snapshot_sha256": file_hash(snapshot_path),
            "candidates": str(candidates.resolve()), "workbook": str(Path(workbook).resolve()) if workbook else None,
            "incoming": str(incoming), "excel_export": excel, "baseline_policy": "fixed; no automatic adoption or approval",
            "last_check_at": utc_now(), "checks": [{"source_sha256": baseline["source_sha256"], "report": result["report"],
                "fingerprint": report["fingerprint"], "checked_at": utc_now(), "baseline_check": True}]}
        write_json(out / "monitor.json", state)
        dashboard(out, state)
        return {"status": "initialized", "baseline_clauses": baseline["clause_count"], "input_filter": report["input_filter"],
                "incoming": str(incoming), **result}


def check_pdf(pdf: Path, root=DEFAULT_RUN, *, version=None, device="cuda", ocr=False, cache_dir=Path(".cache/docling"),
              clause_map=None, allow_structural_change=False, prepare_fn=None):
    from requirements_extraction_pipeline.conversion import prepare_pdf
    pdf, root = Path(pdf), Path(root)
    if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
        raise ValueError("A local PDF file is required: " + str(pdf))
    with run_lock(root):
        state, baseline = _load_state(root)
        source_hash = file_hash(pdf)
        folder = root.resolve() / "versions" / source_hash
        archive = folder / "source.pdf"
        archive_pdf(pdf, archive, source_hash)
        if (folder / "snapshot.json").exists():
            current = read_snapshot(folder / "snapshot.json")
            if current["source_sha256"] != source_hash:
                raise ValueError("Saved version snapshot does not match the PDF.")
        else:
            converter = prepare_fn or prepare_pdf
            converter(archive, folder / "prepared", device=device, ocr=ocr, cache_dir=cache_dir)
            current = snapshot_from_prepared(folder / "prepared", version or pdf.stem, state["source_id"])
            if current["source_sha256"] != source_hash:
                raise ValueError("Prepared revision does not match the supplied PDF.")
            current["original_source_path"] = str(pdf.resolve())
            current["archived_source_path"] = str(archive)
            save_snapshot(current, folder / "snapshot.json")
        if version:
            current = {**current, "version": version}
        workbook = Path(state["workbook"]) if state["workbook"] else None
        report = build_report(baseline, current, Path(state["candidates"]), workbook=workbook,
                              clause_map=clause_map, excel=state["excel_export"], allow_structural_change=allow_structural_change)
        result = write_comparison(report, root.resolve() / "comparisons" / report["fingerprint"][:20])
        if not any(item["fingerprint"] == report["fingerprint"] for item in state["checks"]):
            state["checks"].append({"source_sha256": source_hash, "report": result["report"], "fingerprint": report["fingerprint"],
                                    "checked_at": utc_now(), "baseline_check": source_hash == baseline["source_sha256"]})
        state["last_check_at"] = utc_now()
        write_json(root / "monitor.json", state)
        dashboard(root, state)
        return {"status": "checked", **result}


def scan(root=DEFAULT_RUN, folder=None, pattern="*.pdf", **kwargs):
    root = Path(root)
    state = read_json(root / "monitor.json")
    incoming = Path(folder or state["incoming"])
    if not incoming.is_dir():
        raise ValueError("Updates folder does not exist: " + str(incoming))
    results, errors = [], []
    for pdf in sorted(incoming.glob(pattern)):
        if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
            continue
        try:
            results.append({"pdf": str(pdf.resolve()), **check_pdf(pdf, root, **kwargs)})
        except Exception as exc:
            # Failed files remain unrecorded and are retried on the next poll.
            errors.append({"pdf": str(pdf.resolve()), "error_type": type(exc).__name__,
                           "reason": str(exc) if isinstance(exc, (ValueError, FileNotFoundError)) else "Conversion failed; no successful comparison was recorded."})
    summary = {"status": "completed_with_errors" if errors else "complete", "files": len(results) + len(errors),
               "new_comparisons": sum(not r["cached"] for r in results), "results": results, "errors": errors, "api_calls": 0}
    # Record every folder poll, including empty folders and conversion failures.
    with run_lock(root):
        latest = read_json(root / "monitor.json")
        latest["last_scan"] = {"at": utc_now(), "folder": str(incoming.resolve()),
                               **{k: v for k, v in summary.items() if k not in {"results", "api_calls"}}}
        write_json(root / "monitor.json", latest)
        dashboard(root, latest)
    return summary


def watch(root=DEFAULT_RUN, *, interval=60, folder=None, pattern="*.pdf", callback=print, **kwargs):
    if interval < 1:
        raise ValueError("Polling interval must be at least one second.")
    try:
        while True:
            callback(scan(root, folder, pattern, **kwargs))
            time.sleep(interval)
    except KeyboardInterrupt:
        return {"status": "stopped", "api_calls": 0}


def dashboard(root, state):
    e = lambda v: html.escape(str(v), quote=True)
    links = []
    for item in state["checks"]:
        path = Path(item["report"]).parent / "review.html"
        relative = path.relative_to(Path(root).resolve()).as_posix()
        links.append(f'<li><a href="{e(relative)}">{e(item["source_sha256"][:16])}</a> · {e(item["checked_at"])}'
                     + (' · baseline self-check' if item["baseline_check"] else ' · revision comparison') + '</li>')
    last_scan = state.get("last_scan")
    scan_note = (f'<p>Last folder scan: {e(last_scan["at"])} · {e(last_scan["status"])} · {e(last_scan["files"])} files · '
                 f'{e(last_scan["new_comparisons"])} new comparisons</p>') if last_scan else '<p>No folder scan recorded yet.</p>'
    write_text(Path(root) / "review.html", '<!doctype html><html lang="en"><meta charset="utf-8"><title>Source monitoring</title>'
               '<style>body{font:16px/1.6 system-ui;max-width:1000px;margin:40px auto;padding:0 24px}li{margin:16px 0}p{overflow-wrap:anywhere}</style>'
               '<h1>Source monitoring</h1><p>Fixed baseline; changes and impacts remain proposals until reviewed. The watch command must be running or scan must be scheduled for new files to be checked.</p>'
               f'<p>Updates folder: {e(state["incoming"])}</p><p>Last PDF comparison: {e(state["last_check_at"])}</p>' + scan_note + '<ul>' + ''.join(links) + '</ul></html>')
