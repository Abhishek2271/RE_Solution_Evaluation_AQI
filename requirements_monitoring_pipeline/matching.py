"""Conservative, deterministic clause alignment. No model or semantic claims."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher

MATCHING_VERSION = "1"


def normalized(text: str) -> str:
    # Keep case, punctuation, negation, units and numbers significant.
    return " ".join(unicodedata.normalize("NFC", text).split())


def body(clause: dict) -> str:
    if "body" in clause:
        return clause["body"]
    spans = clause.get("spans", [])
    if spans and spans[0]["start"] == 0:
        return clause["text"][spans[0]["end"]:].lstrip("\r\n")
    return clause["text"].partition("\n")[2]


def content_key(clause: dict) -> tuple[str, str]:
    return normalized(clause["heading"]), normalized(body(clause))


def text_changes(previous: str, current: str) -> list[dict]:
    left = list(re.finditer(r"\s+|\S+", previous))
    right = list(re.finditer(r"\s+|\S+", current))
    matcher = SequenceMatcher(None, [t.group() for t in left], [t.group() for t in right], autojunk=False)
    result = []
    def interval(tokens, start, end, text):
        first = tokens[start].start() if start < len(tokens) else len(text)
        last = tokens[end - 1].end() if end > start else first
        return first, last
    for operation, a, b, c, d in matcher.get_opcodes():
        if operation == "equal":
            continue
        old_start, old_end = interval(left, a, b, previous)
        new_start, new_end = interval(right, c, d, current)
        result.append({"operation": operation, "old_start": old_start, "old_end": old_end,
                       "new_start": new_start, "new_end": new_end,
                       "old_text": previous[old_start:old_end], "new_text": current[new_start:new_end]})
    return result


def similarity(old: dict, new: dict) -> tuple[float, float]:
    left, right = re.findall(r"\w+|[^\w\s]", normalized(body(old))), re.findall(r"\w+|[^\w\s]", normalized(body(new)))
    heading = SequenceMatcher(None, normalized(old["heading"]).casefold(), normalized(new["heading"]).casefold(), autojunk=False).ratio()
    if not left or not right:
        return 0.0, heading
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    if matcher.quick_ratio() < 0.60:
        return 0.0, heading
    return matcher.ratio(), heading


def align_clauses(previous: list[dict], current: list[dict], clause_map: dict[str, str] | None = None) -> list[dict]:
    old = {c["clause_id"]: c for c in previous}
    new = {c["clause_id"]: c for c in current}
    if len(old) != len(previous) or len(new) != len(current):
        raise ValueError("Duplicate clause numbers require segmentation review before monitoring.")
    manual = clause_map or {}
    if not isinstance(manual, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in manual.items()):
        raise ValueError("Clause map must be an object mapping old clause numbers to new clause numbers.")
    if len(set(manual.values())) != len(manual):
        raise ValueError("Clause map must be one-to-one; split/merge cases require review.")
    if set(manual) - old.keys() or set(manual.values()) - new.keys():
        raise ValueError("Clause map refers to absent clause numbers.")
    links, used_old, used_new = [], set(), set()
    def link(a, b, method, score=1.0):
        links.append((a, b, method, round(score, 4)))
        used_old.add(a)
        used_new.add(b)
    for a, b in manual.items():
        link(a, b, "manual_clause_map")
    # Unique complete content can identify a move even when numbers were reused.
    old_keys = Counter(content_key(c) for k, c in old.items() if k not in used_old)
    new_keys = Counter(content_key(c) for k, c in new.items() if k not in used_new)
    new_by_key = {content_key(c): k for k, c in new.items() if k not in used_new}
    for a, clause in old.items():
        key = content_key(clause)
        if a not in used_old and old_keys[key] == new_keys[key] == 1:
            link(a, new_by_key[key], "unique_normalized_content")
    for identifier in old:
        if identifier in new and identifier not in used_old and identifier not in used_new:
            link(identifier, identifier, "same_clause_number")
    remaining_old = [k for k in old if k not in used_old]
    remaining_new = [k for k in new if k not in used_new]
    scores = {}
    for a in remaining_old:
        for b in remaining_new:
            ratio, heading = similarity(old[a], new[b])
            if ratio >= 0.60:
                scores[a, b] = (ratio, heading, 0.85 * ratio + 0.15 * heading)
    by_old = {a: sorted([(b, *scores[a, b]) for b in remaining_new if (a, b) in scores], key=lambda t: t[-1], reverse=True)
              for a in remaining_old}
    by_new = {b: sorted([(a, *scores[a, b]) for a in remaining_old if (a, b) in scores], key=lambda t: t[-1], reverse=True)
              for b in remaining_new}
    for a in remaining_old:
        ranked = by_old[a]
        if not ranked:
            continue
        b, ratio, heading, score = ranked[0]
        reverse = by_new[b]
        margin_old = score - (ranked[1][-1] if len(ranked) > 1 else 0)
        margin_new = score - (reverse[1][-1] if len(reverse) > 1 else 0)
        if (ratio >= 0.90 and heading >= 0.85 and margin_old >= 0.08 and margin_new >= 0.08
                and reverse[0][0] == a and b not in used_new):
            link(a, b, "mutual_unique_similarity_candidate", score)
    # Never silently collapse ambiguous renumbering, splits or merges.
    rows = []
    for a, b, method, score in links:
        rows.append(_row(old[a], new[b], method, score))
    for a in old:
        if a not in used_old:
            row = _row(old[a], None, "unmatched", None)
            row["possible_counterparts"] = [{"clause_id": b, "score": round(score, 4)}
                for b, ratio, heading, score in by_old.get(a, [])[:3] if b not in used_new]
            row["possible_split_or_merge"] = _fragments(old[a], [new[b] for b in new if b not in used_new])
            rows.append(row)
    for b in new:
        if b not in used_new:
            row = _row(None, new[b], "unmatched", None)
            row["possible_counterparts"] = [{"clause_id": a, "score": round(score, 4)}
                for a, ratio, heading, score in by_new.get(b, [])[:3] if a not in used_old]
            row["possible_split_or_merge"] = _fragments(new[b], [old[a] for a in old if a not in used_old])
            rows.append(row)
    order_old, order_new = {k: i for i, k in enumerate(old)}, {k: i for i, k in enumerate(new)}
    rows.sort(key=lambda r: (0, order_old[r["before"]["clause_id"]]) if r["before"] else (1, order_new[r["after"]["clause_id"]]))
    return rows


def _fragments(clause: dict, others: list[dict]) -> list[str]:
    text = normalized(body(clause))
    if len(text) < 40:
        return []
    return [other["clause_id"] for other in others
            if len(normalized(body(other))) >= 40
            and (normalized(body(other)) in text or text in normalized(body(other)))]


def _view(clause):
    if clause is None:
        return None
    return {"clause_id": clause["clause_id"], "clause_uid": clause["clause_uid"], "heading": clause["heading"],
            "text": clause["text"], "pdf_pages": sorted({p["pdf_page"] for s in clause["spans"] for p in s["provenance"]}),
            "role": clause["role"], "content_kind": clause["content_kind"], "content_hash": clause["content_hash"]}


def _row(old, new, method, score):
    if old is None:
        kind = "added"
    elif new is None:
        kind = "removed"
    elif content_key(old) == content_key(new):
        kind = "renumbered" if old["clause_id"] != new["clause_id"] else "unchanged" if old["text"] == new["text"] else "formatting_only"
    else:
        kind = "renumbered_and_modified" if old["clause_id"] != new["clause_id"] else "modified"
    previous, current = old["text"] if old else "", new["text"] if new else ""
    changes = text_changes(previous, current) if kind != "unchanged" else []
    modified_text = " ".join(c["old_text"] + " " + c["new_text"] for c in changes)
    flags = []
    if kind in {"modified", "renumbered_and_modified", "added", "removed"}:
        if re.search(r"\b(?:shall|must|should|may|can|not|never|no)\b", modified_text, re.I):
            flags.append("modality_or_negation_wording_changed")
        # Compare bodies to avoid counting clause renumbering itself as a numerical limit.
        if re.findall(r"\d+(?:[.,]\d+)*", body(old) if old else "") != re.findall(r"\d+(?:[.,]\d+)*", body(new) if new else ""):
            flags.append("numbers_or_numeric_references_changed")
    if method == "mutual_unique_similarity_candidate":
        flags.append("inferred_renumbering_requires_confirmation")
    return {"change_type": kind, "before": _view(old), "after": _view(new),
            "matching": {"method": method, "score": score, "semantic_equivalence_confirmed": False},
            "text_changes": changes, "review_flags": flags,
            "review_status": "not_required_for_text_comparison" if kind in {"unchanged", "formatting_only"} else "pending_review",
            "approval_status": "not_requested" if kind in {"unchanged", "formatting_only"} else "proposed; not approved"}
