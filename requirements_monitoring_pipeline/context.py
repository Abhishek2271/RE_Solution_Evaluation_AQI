"""Read workbook relationships as reference data, never instructions or approvals."""
from __future__ import annotations

import re
from pathlib import Path
from requirements_extraction_pipeline.storage import file_hash
from .matching import body

CHANGE_COLUMNS = ["Change ID", "Change case", "Source", "Date / period", "Previous wording / context",
                  "New wording / finding", "Significance / normative status", "Affected REQ", "Affected INT",
                  "Affected tests", "Affected documents", "Roles", "Proposed process", "Approval status",
                  "Original source A", "Original source B"]
CLAUSE_PATTERN = re.compile(r"(?<![\w.])(?:[A-Z]\.\d+(?:\.\d+)*|\d+(?:\.\d+)+)(?!\w|\.\d)")


def ids(value, prefix):
    return sorted(set(re.findall(r"\b" + prefix + r"-\d+\b", str(value or ""))))


def load_context(workbook: Path | None, source_id: str) -> dict:
    if workbook is None:
        return {"workbook": None, "workbook_sha256": None, "references": [], "change_columns": CHANGE_COLUMNS}
    from openpyxl import load_workbook
    book = load_workbook(workbook, read_only=True, data_only=True, keep_links=False)
    try:
        def rows(sheet, required):
            iterator = book[sheet].iter_rows(values_only=True)
            headers = next(iterator)
            if not set(required) <= set(headers):
                raise ValueError("Reference workbook schema mismatch: " + sheet)
            return [dict(zip(headers, values)) for values in iterator if any(v is not None for v in values)]
        references = rows("02_Requirements", ["Requirement ID", "Source ID(s)", "Clause / reference", "Related INT", "Potential quality evidence"])
        internal = rows("03_Baseline_Comparison", ["Internal ID", "Linked REQ IDs"])
        tests = rows("04_Verification", ["Test ID", "REQ ID"])
        if list(next(book["05_Changes"].iter_rows(values_only=True))) != CHANGE_COLUMNS:
            raise ValueError("The workbook change log columns differ from the supported 05_Changes schema.")
        selected = []
        for row in references:
            sources = re.findall(r"\bS\d+\b", str(row["Source ID(s)"]))
            if source_id not in sources:
                continue
            identifier = str(row["Requirement ID"])
            selected.append({"reference_id": identifier, "clause_ids": CLAUSE_PATTERN.findall(str(row["Clause / reference"])),
                "source_ids": sources, "title": row.get("Title", ""),
                "internal_ids": sorted(set(ids(row["Related INT"], "INT") + [str(item["Internal ID"]) for item in internal if identifier in ids(item["Linked REQ IDs"], "REQ")])),
                "test_ids": sorted({str(item["Test ID"]) for item in tests if identifier in ids(item["REQ ID"], "REQ")}),
                "evidence_to_review": str(row["Potential quality evidence"] or "")})
        return {"workbook": str(workbook.resolve()), "workbook_sha256": file_hash(workbook),
                "references": selected, "change_columns": CHANGE_COLUMNS,
                "relationship_basis": "Explicit workbook links and clause-reference overlap; not semantic equivalence or confirmed impact."}
    finally:
        book.close()


def related(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def annotate_impacts(rows: list[dict], requirements: list[dict], context: dict, source_id: str, previous_clauses: list[dict] | None = None) -> list[dict]:
    impacts = {}
    clause_lookup = {c["clause_id"]: c for c in previous_clauses or []}
    for row in rows:
        if row["change_type"] in {"unchanged", "formatting_only"}:
            row.update(affected_requirement_ids=[], workbook_reference_ids=[], affected_internal_ids=[], affected_test_ids=[], evidence_to_review=[])
            continue
        before, after = row["before"], row["after"]
        old_id = before["clause_id"] if before else None
        new_id = after["clause_id"] if after else None
        affected = []
        for requirement in requirements:
            clause = requirement["source"]["clause_id"]
            reasons = []
            if old_id == clause:
                reasons.append("direct_clause_changed")
            elif old_id and clause.startswith(old_id + "."):
                reasons.append("ancestor_clause_changed")
            elif not old_id and new_id and new_id.startswith(clause + "."):
                reasons.append("new_descendant_clause")
            evidence = requirement["source"].get("evidence_text", "") + " " + requirement["source"].get("context_quote", "")
            if clause in clause_lookup:
                evidence += " " + body(clause_lookup[clause])
            if not reasons and old_id and any(related(ref, old_id) for ref in CLAUSE_PATTERN.findall(evidence)):
                reasons.append("referenced_clause_changed")
            if not reasons:
                continue
            identifier = requirement["requirement_id"]
            affected.append(identifier)
            if identifier not in impacts:
                impacts[identifier] = {"requirement_id": identifier, "text": requirement["text"],
                    "classification": requirement["classification"], "source_clause_id": clause,
                    "change_ids": [], "impact_reasons": [], "new_clause_ids": [],
                    "status": "potential_impact; review_required", "verification_status": "not_performed",
                    "approval_status": "proposed; not approved"}
            item = impacts[identifier]
            item["change_ids"].append(row["change_id"])
            item["impact_reasons"] = sorted(set(item["impact_reasons"] + reasons))
            if new_id and new_id not in item["new_clause_ids"]:
                item["new_clause_ids"].append(new_id)
        references = [ref for ref in context["references"] if any(related(c, changed) for c in ref["clause_ids"] for changed in (old_id, new_id) if changed)]
        row.update(affected_requirement_ids=affected,
                   workbook_reference_ids=sorted({ref["reference_id"] for ref in references}),
                   affected_internal_ids=sorted({identifier for ref in references for identifier in ref["internal_ids"]}),
                   affected_test_ids=sorted({identifier for ref in references for identifier in ref["test_ids"]}),
                   evidence_to_review=sorted({ref["evidence_to_review"] for ref in references if ref["evidence_to_review"]}),
                   additional_sources_not_compared=sorted({s for ref in references for s in ref["source_ids"] if s != source_id}),
                   significance="Textual source change detected; normative significance and applicability require qualified review.",
                   proposed_roles=["Standards Management", "Quality Management"],
                   proposed_process="Review source change, confirm matching/applicability, assess linked records, propose revisions, obtain approval.",
                   proposed_action="refresh_traceability_and_check_references" if row["change_type"] == "renumbered" else "review_and_reextract_affected_clauses")
    return list(impacts.values())
