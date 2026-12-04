"""Conservative clause reconstruction with block-level source mapping."""

from __future__ import annotations

import re

from .storage import digest

SEGMENTATION_VERSION = "2"
CLAUSE_HEADING = re.compile(r"^\s*((?:[A-Z]\.)?\d+(?:\.\d+){0,5})\.?\s*(.*)$")
FURNITURE = re.compile(
    r"for\s+internal\s+use\s+only|machine\s+translated\s+by\s+google|"
    r"document\s+provided\s+by\s+the\s+vda|qmc\s+internet\s+portal|"
    r"all\s+rights\s+reserved|^\s*©", re.I,
)


def heading_parts(block: dict) -> tuple[str, str] | None:
    text = " ".join(block["text"].split())
    if re.search(r"\.{3,}", text):
        return None
    match = CLAUSE_HEADING.match(text)
    if match:
        number, title = match.groups()
    elif block["label"] in {"section_header", "title"}:
        # Translated PDFs sometimes place a wrapped heading's number after its title.
        matches = list(re.finditer(r"(?<![\w.])((?:[A-Z]\.)?\d+(?:\.\d+){0,5})(?![\w.])", text))
        if len(matches) != 1:
            return None
        candidate = matches[0]
        number = candidate.group(1)
        title = (text[:candidate.start()] + text[candidate.end():]).strip(" .")
    else:
        return None
    # A number inside an ordinary sentence or a list is not a heading.
    if block["label"] not in {"section_header", "title"}:
        if number.count(".") < 1 or len(text) > 200 or not title or title[0] in ");:,":
            return None
        if title[0].islower():
            return None
    if not number.startswith(tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) and int(number.split(".")[0]) > 10:
        return None
    return number, title


def build_clauses(blocks: list[dict], document_id: str) -> tuple[list[dict], dict]:
    clauses: list[dict] = []
    current: dict | None = None
    parents: dict[str, str] = {}
    skipped: list[dict] = []
    orphan_blocks: list[str] = []

    def append_block(block: dict) -> None:
        nonlocal current
        if current is None:
            orphan_blocks.append(block["block_id"])
            return
        canonical = "\n".join(" ".join(line.split()) for line in block["text"].splitlines() if line.strip())
        prefix = "\n" if current["text"] else ""
        start = len(current["text"]) + len(prefix)
        current["text"] += prefix + canonical
        current["spans"].append({
            "start": start, "end": start + len(canonical),
            "block_id": block["block_id"], "provenance": block["provenance"],
        })

    def finish() -> None:
        if current is not None:
            body = current["text"][current["spans"][0]["end"]:].strip() if current["spans"] else ""
            current["content_kind"] = "heading_only" if not body else "reference_only" if re.fullmatch(
                r"(?:See\s+(?:the\s+)?requirements\s+of\s+ISO\s*9001\s*:\s*2015\.?\s*)+", body, re.I
            ) else "substantive"
            current["content_hash"] = digest({"text": current["text"], "heading": current["heading"], "parents": current["parent_headings"]})
            current["clause_uid"] = f"{document_id}:{current['clause_id']}:{len(clauses):04d}"
            clauses.append(current)

    for block in blocks:
        text = block["text"].strip()
        reason = None
        if block["label"] in {"page_header", "page_footer"} or FURNITURE.search(text):
            reason = "page_furniture"
        elif re.search(r"\.{3,}\s*\d+", text) or block["label"] == "table_of_contents":
            reason = "table_of_contents"
        if reason:
            skipped.append({"block_id": block["block_id"], "reason": reason})
            continue
        heading = heading_parts(block)
        if heading:
            finish()
            number, title = heading
            prefixes = [".".join(number.split(".")[:i]) for i in range(1, len(number.split(".")))]
            hierarchy = [f"{prefix} {parents[prefix]}" for prefix in prefixes if prefix in parents]
            parents[number] = title
            is_annex = number[0].isalpha()
            role = "annex_review" if is_annex else "normative" if int(number.split(".")[0]) >= 4 else "context"
            current = {
                "document_id": document_id, "clause_id": number, "heading": title,
                "parent_headings": hierarchy, "role": role, "text": "", "spans": [],
            }
        append_block(block)
    finish()
    if not clauses:
        raise ValueError("No numbered clauses detected. Inspect blocks.jsonl and the PDF reading order.")
    duplicate_ids = sorted({c["clause_id"] for c in clauses if sum(x["clause_id"] == c["clause_id"] for x in clauses) > 1})
    return clauses, {
        "segmentation_version": SEGMENTATION_VERSION,
        "clause_count": len(clauses), "normative_clause_count": sum(c["role"] == "normative" for c in clauses),
        "annex_clause_count": sum(c["role"] == "annex_review" for c in clauses),
        "reference_only_clauses": [c["clause_id"] for c in clauses if c["content_kind"] == "reference_only"],
        "heading_only_clauses": [c["clause_id"] for c in clauses if c["content_kind"] == "heading_only"],
        "duplicate_clause_ids": duplicate_ids, "skipped_blocks": skipped,
        "unassigned_blocks": orphan_blocks,
        "warnings": (["Repeated clause IDs: inspect whether table-of-contents entries were misclassified."] if duplicate_ids else [])
        + (["Text before the first recognized clause was retained only in blocks.jsonl."] if orphan_blocks else []),
    }


def evidence_locations(clause: dict, start: int, end: int) -> list[dict]:
    """Return contributing block boxes, not invented character-level coordinates."""
    locations = []
    for span in clause["spans"]:
        if span["start"] < end and span["end"] > start:
            for provenance in span["provenance"]:
                item = {"block_id": span["block_id"], **provenance}
                if item not in locations:
                    locations.append(item)
    return locations

