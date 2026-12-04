"""Conservative preservation checks. These cannot certify semantic equivalence."""

from __future__ import annotations

import json
import re

from .grammar import LessValidator


def words(text: str) -> set[str]:
    # Small inflection normalization, not synonym matching or a semantic score.
    result = set()
    for word in re.findall(r"[a-z0-9]+", text.casefold()):
        if word in {"the", "a", "an", "to", "of", "in", "on", "by", "as", "be", "and", "or", "for", "with"}:
            continue
        if len(word) > 5:
            for suffix in ("ing", "ed", "es", "s"):
                if word.endswith(suffix):
                    word = word[:-len(suffix)].rstrip("e")
                    break
            else:
                word = word.rstrip("e")
        result.add(word)
    return result


def expanded_statement(statement: str, vocabulary: dict) -> tuple[str, list[str]]:
    lookup = {}
    for term in vocabulary["terms"]:
        if term["term_id"] not in lookup or term.get("ess_declare", True):
            lookup[term["term_id"]] = term
    used = []
    def expand(match):
        token = match.group()
        term = lookup.get(token)
        if term is None:
            return token
        if token not in used:
            used.append(token)
        # Quoted source text remains literal; names are expanded exactly once.
        return token if token.startswith('"') else term["definition"]
    expanded = re.sub(r'"(?:\\.|[^"\\])*"|[A-Za-z_][A-Za-z0-9_]*', expand, statement)
    return expanded, used


def validate_candidate(record: dict, item: dict, validator: LessValidator, vocabulary: dict) -> dict:
    statement = item.get("less", "") if isinstance(item, dict) else ""
    errors = validator.validate_statement(record, statement)
    flags = []
    if not isinstance(item, dict) or item.get("requirement_id") != record["requirement_id"]:
        errors.append("requirement_id_changed")
    if not isinstance(statement, str):
        statement = ""
    notes = item.get("notes", []) if isinstance(item, dict) else []
    unresolved = item.get("unresolved", []) if isinstance(item, dict) else []
    for name, value in [("notes", notes), ("unresolved", unresolved)]:
        if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
            errors.append("invalid_model_field:" + name)
    notes = notes if isinstance(notes, list) and all(isinstance(s, str) for s in notes) else []
    unresolved = unresolved if isinstance(unresolved, list) and all(isinstance(s, str) for s in unresolved) else []
    if unresolved:
        errors.append("model_reported_unresolved_meaning")
    expanded, used = expanded_statement(statement, vocabulary)
    expressed = words(expanded)
    coverage = {}
    for field in ("actor", "action", "object", "condition", "exception", "timing"):
        text = record["attributes"].get(field, "")
        expected = words(text)
        missing = sorted(expected - expressed)
        coverage[field] = {"missing_terms": missing, "expected_terms": len(expected),
                           "lexical_coverage": round(1 - len(missing) / len(expected), 4) if expected else None}
        # Qualifiers are especially easy to drop. Lexical absence is a repair trigger,
        # not evidence that lexical presence proves the logic is correct.
        if missing and field in {"condition", "exception", "timing"}:
            errors.append("source_feature_not_preserved:" + field)
        elif missing:
            flags.append("lexical_difference:" + field)
    source_numbers = set(re.findall(r"\b\d+(?:\.\d+)?\b", " ".join(record["attributes"].values())))
    output_numbers = set(re.findall(r"\b\d+(?:\.\d+)?\b", expanded))
    if source_numbers - output_numbers:
        errors.append("source_quantity_not_preserved")
    # New numbers cannot be inferred from paraphrases; allow only numbers in supplied source data.
    source_data = json.dumps({"text": record["text"], "source": {
        k: record["source"].get(k, "") for k in ("evidence_text", "context_quote")},
        "attributes": record["attributes"]}, ensure_ascii=False)
    if output_numbers - set(re.findall(r"\b\d+(?:\.\d+)?\b", source_data)):
        errors.append("unsupported_quantity_added")
    if '"' in statement:
        flags.append("quoted_fragments_are_opaque_to_logical_analysis")
    if not record["attributes"].get("actor", "").strip():
        flags.append("grammatical_subject_requires_review")
    if re.search(r"\bIF\s+AND\s+ONLY\s+IF\b", statement):
        flags.append("biconditional_requires_source_review")
    return {"requirement_id": record["requirement_id"], "less": statement.strip(), "model_less": statement,
            "validation_errors": sorted(set(errors)), "review_flags": sorted(set(flags)),
            "field_coverage": coverage, "used_term_ids": used, "model_notes": notes,
            "unresolved": unresolved, "semantic_review_status": "unreviewed", "original": record}
