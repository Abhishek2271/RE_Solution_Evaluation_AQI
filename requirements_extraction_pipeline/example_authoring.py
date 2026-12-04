"""Offline authoring of five examples from four workbook references, grounded in the PDF.

The workbook supplies requirement identity, clause reference and a human paraphrase.
The PDF supplies every extraction quote. Labels below are curated for this translated
edition; missing or changed source wording causes an explicit failure, never fuzzy pairing.
"""

from __future__ import annotations

import re
from pathlib import Path

from .classification import load_strength_rules
from .few_shot import load_few_shot_profile
from .storage import file_hash, read_json, read_jsonl, utc_now, write_json

SELECTED_REFERENCE_IDS = ("REQ-001", "REQ-004", "REQ-006", "REQ-008")
EXPECTED_CLAUSES = {"REQ-001": "4.3.2", "REQ-004": "7.1.5.1.1", "REQ-006": "7.5.3.2.2", "REQ-008": "8.2.3.1.2"}


def _annotation(quote: str, *, action: str, obj: str, paraphrase: str, actor: str = "", cue: str = "must",
                category: str = "binding_obligation", condition: str = "", timing: str = "", context_quote: str = "") -> dict:
    kind, modality = {"binding_obligation": ("requirement", "shall"), "permission": ("permission", "may"),
                      "recommendation": ("recommendation", "should")}[category]
    return {"extraction_class": kind, "extraction_text": quote, "attributes": {
        "actor": actor, "action": action, "object": obj, "modality": modality,
        "condition": condition, "exception": "", "timing": timing, "paraphrase": paraphrase,
        "context_quote": context_quote, "strength_category": category, "classification_cue": cue,
        "classification_reason": {"binding_obligation": "Must imposes an explicit obligation in the quoted source.",
                                  "permission": "May permits an alternative, subject to the stated customer approval.",
                                  "recommendation": "Should makes this action and its time period a recommendation."}[category],
    }}


def build_examples(workbook: Path, prepared: Path, out: Path, strength_guide: str) -> dict:
    from openpyxl import load_workbook

    manifest = read_json(prepared / "manifest.json")
    for name, expected in manifest["artifact_hashes"].items():
        if file_hash(prepared / name) != expected:
            raise ValueError(f"Prepared source changed: {name}")
    clauses = read_jsonl(prepared / "clauses.jsonl")
    book = load_workbook(workbook, read_only=True, data_only=True, keep_links=False)
    records = {}
    try:
        sheet = book.worksheets[1]
        iterator = sheet.iter_rows(values_only=True)
        headers = next(iterator)
        for row_number, values in enumerate(iterator, 2):
            row = dict(zip(headers, values))
            reference_id = row.get("Requirement ID")
            if reference_id in SELECTED_REFERENCE_IDS:
                if reference_id in records:
                    raise ValueError(f"Duplicate selected reference: {reference_id}")
                if row.get("Source ID(s)") != "S01" or row.get("Clause / reference") != EXPECTED_CLAUSES[reference_id]:
                    raise ValueError(f"Source/reference mismatch for {reference_id}; do not reuse annotations across sources.")
                matches = [c for c in clauses if c["clause_id"] == row["Clause / reference"]]
                if len(matches) != 1:
                    raise ValueError(f"Cannot uniquely find source clause for {reference_id}.")
                records[reference_id] = {"row": row, "row_number": row_number, "clause": matches[0], "worksheet": sheet.title}
    finally:
        book.close()
    if set(records) != set(SELECTED_REFERENCE_IDS):
        raise ValueError("The four selected IATF sample requirements were not all found in worksheet 2.")
    examples = []

    def add(reference_id: str, suffix: str, text: str, annotations: list[dict]) -> None:
        record = records[reference_id]
        clause = record["clause"]
        start = clause["text"].find(text)
        if start < 0 or any(annotation["extraction_text"] not in text for annotation in annotations):
            raise ValueError(f"Example for {reference_id} is not verbatim in its source clause.")
        examples.append({
            "example_id": f"XLS-{reference_id}-{suffix}", "reference_id": reference_id,
            "clause_id": clause["clause_id"], "title": record["row"]["Title"],
            "workbook_row": record["row_number"], "workbook_sheet": record["worksheet"],
            "workbook_paraphrase": record["row"]["Atomic / verifiable paraphrase"],
            "annotation_note": "Workbook paraphrase adapted/split where needed to match only the current translated PDF passage. Project applicability and suggested evidence are excluded.",
            "source_clause_uid": clause["clause_uid"], "source_char_start": start, "source_char_end": start + len(text),
            "data": {"text": text, "extractions": annotations},
        })

    def body(reference_id: str) -> str:
        return records[reference_id]["clause"]["text"].split("\n", 1)[1]

    csr = body("REQ-001")
    if "must be evaluated and incorporated" not in csr:
        raise ValueError("REQ-001 source wording changed; review the curated annotations.")
    first_duty = csr.split(" and incorporated", 1)[0]
    second_start = csr.index("incorporated")
    add("REQ-001", "CSR", csr, [
        _annotation(first_duty, action="evaluate", obj="customer-specific requirements", paraphrase="Customer-specific requirements must be evaluated."),
        _annotation(csr[second_start:], action="incorporate", obj="customer-specific requirements into the scope of the organization's quality management system",
                    paraphrase="Customer-specific requirements must be incorporated into the scope of the organization's quality management system.",
                    context_quote=csr[:second_start].rstrip()),
    ])
    msa = body("REQ-004").split("\nNOTE:", 1)[0]
    sentences = re.split(r"(?<=[.!?])\s+", msa)
    if len(sentences) != 3 or "suitability" not in sentences[0] or "must correspond" not in sentences[1] or "may be used" not in sentences[2]:
        raise ValueError("REQ-004 source wording changed; review the curated annotations.")
    add("REQ-004", "MSA", msa, [
        _annotation(sentences[0], action="verify", obj="the suitability of the testing processes",
                    condition="For all types of tests and measurements specified in the production control plan, and for all test and measurement systems listed therein",
                    paraphrase="The suitability of the testing processes must be verified for the specified types of tests, measurements and listed systems."),
        _annotation(sentences[1], action="correspond", obj="methods and acceptance criteria in the reference manuals for the evaluation of measurement systems",
                    actor="The methods and acceptance criteria used", paraphrase=sentences[1]),
        _annotation(sentences[2], action="use", obj="other analytical methods and acceptance criteria", cue="may", category="permission",
                    condition="with the customer's approval", paraphrase=sentences[2]),
    ])
    technical = body("REQ-006")
    first = technical.split("\n", 1)[0]
    recommendation = next((line for line in technical.splitlines() if line.startswith("An assessment should")), "")
    if "must have a documented process" not in first or not recommendation or "10 working days" not in recommendation:
        raise ValueError("REQ-006 source wording changed; review the curated annotations.")
    add("REQ-006", "PROCESS", first, [
        _annotation(first, actor="The organization", action="have", obj="a documented process describing evaluation, distribution and implementation of customer technical standards/specifications and related changes",
                    timing="if required, in accordance with the customer's schedule", paraphrase=first),
    ])
    add("REQ-006", "SHOULD", recommendation, [
        _annotation(recommendation, action="carry out", obj="an assessment of the change to technical standards/specifications", cue="should", category="recommendation",
                    timing="within 10 working days of receiving notification of the change to technical standards/specifications", paraphrase=recommendation),
    ])
    special = body("REQ-008")
    if "must meet customer requirements" not in special:
        raise ValueError("REQ-008 source wording changed; review the curated annotations.")
    add("REQ-008", "SPECIAL", special, [
        _annotation(special, actor="The organization", action="meet", obj="customer requirements regarding labeling, release documentation, and control of special characteristics", paraphrase=special),
    ])
    rules = load_strength_rules(strength_guide)
    result = {
        "schema_version": 1, "created_at": utc_now(),
        "source_workbook": str(workbook.resolve()), "source_workbook_sha256": file_hash(workbook),
        "source_document_sha256": manifest["config"]["source_sha256"],
        "prepared_fingerprint": manifest["fingerprint"], "classification_rules_sha256": rules.source["sha256"],
        "excluded_reference_ids": list(SELECTED_REFERENCE_IDS), "excluded_clause_ids": sorted(EXPECTED_CLAUSES.values()),
        "examples": examples,
    }
    write_json(out, result)
    load_few_shot_profile(out, rules)
    return {"profile": str(out), "examples": len(examples), "annotations": sum(len(e["data"]["extractions"]) for e in examples),
            "reference_ids_used": list(SELECTED_REFERENCE_IDS), "api_calls": 0}
