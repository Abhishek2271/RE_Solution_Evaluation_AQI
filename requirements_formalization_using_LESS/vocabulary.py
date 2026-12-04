"""Build a conservative, shared glossary from extraction fields, without model calls.

Terms are candidates, not an approved ontology. Only whitespace and case variants
are merged; synonyms and singular/plural forms remain distinct. Every occurrence
points back to a source requirement and the field from which it was collected.
"""

from __future__ import annotations

import re
import json
import unicodedata
from collections import defaultdict

from requirements_extraction_pipeline.storage import digest

VOCABULARY_VERSION = "3"
SECTIONS = {"component": "Components", "object": "Objects", "verb": "Verbs",
            "condition": "Conditions", "constraint": "Commentary"}
MODAL = re.compile(r"\b(?:must|shall)(?:\s+not)?\b", re.IGNORECASE)


def canonical_phrase(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def term_id(kind: str, phrase: str) -> str:
    normalized = canonical_phrase(phrase)
    slug = re.sub(r"[^a-z0-9]+", "_", normalized).strip("_")
    # LESS permits quoted phrases. Preserve such wording instead of inventing
    # an identifier prefix when the source starts with a number or has no ASCII name.
    return slug if re.fullmatch(r"[a-z][a-z0-9_]*", slug) else json.dumps(" ".join(phrase.split()), ensure_ascii=False)


def replace_term_ids(statement: str, mapping: dict[str, str]) -> str:
    """Rename complete symbols without changing any quoted requirement text."""
    tokens = re.compile(r'"(?:\\.|[^"\\])*"|[A-Za-z_][A-Za-z0-9_]*')
    return tokens.sub(lambda m: m.group() if m.group().startswith('"') else mapping.get(m.group(), m.group()), statement)


def subject_from_text(text: str) -> str:
    """A grammatical subject candidate, never an invented responsible actor."""
    match = MODAL.search(text)
    if not match:
        return ""
    prefix = text[:match.start()].strip(" ,")
    if re.match(r"^(if|when|while|unless|where|after|before)\b", prefix, re.I):
        if "," not in prefix:
            return ""
        prefix = prefix.rsplit(",", 1)[1].strip()
    return prefix


def build_vocabulary(requirements: list[dict], input_sha256: str) -> dict:
    terms: dict[str, dict] = {}
    bindings = {}

    def add(kind: str, phrase: str, record: dict, field: str, *, inferred: bool = False) -> str:
        identity = digest([kind, canonical_phrase(phrase)])
        item = terms.setdefault(identity, {
            "term_hash": identity, "kind": kind, "ess_section": SECTIONS[kind],
            "definition": " ".join(phrase.split()), "aliases": [], "requirement_ids": [],
            "occurrences": [], "review_status": "unreviewed",
        })
        if item["kind"] != kind or canonical_phrase(item["definition"]) != canonical_phrase(phrase):
            raise ValueError("Vocabulary identifier collision.")
        if phrase not in item["aliases"]:
            item["aliases"].append(phrase)
        if record["requirement_id"] not in item["requirement_ids"]:
            item["requirement_ids"].append(record["requirement_id"])
        item["occurrences"].append({
            "requirement_id": record["requirement_id"], "field": field, "phrase": phrase,
            "grammatical_subject_candidate": inferred,
        })
        return identity

    for record in requirements:
        attrs = record["attributes"]
        own = {}
        for field, kind in [("actor", "component"), ("action", "verb"), ("object", "object"),
                            ("condition", "condition"), ("exception", "constraint"), ("timing", "constraint")]:
            phrase = attrs.get(field, "").strip()
            if phrase:
                own[field] = add(kind, phrase, record, "attributes." + field)
        if not attrs.get("actor", "").strip():
            subject = subject_from_text(record["text"])
            if subject:
                own["subject_candidate"] = add("component", subject, record, "text", inferred=True)
        bindings[record["requirement_id"]] = own

    # Keep one declaration per name, rather than manufacturing category prefixes
    # or disambiguation suffixes. Entity terms in Objects can also be subjects.
    # Different meanings or incompatible roles keep their exact quoted wording.
    groups = defaultdict(list)
    for identity, term in terms.items():
        groups[term_id(term["kind"], term["definition"])].append(identity)
    priority = {"object": 0, "component": 1, "verb": 2, "condition": 3, "constraint": 4}
    family = {"object": "entity", "component": "entity", "verb": "verb",
              "condition": "condition", "constraint": "constraint"}
    for base, identities in sorted(groups.items()):
        owner_id = min(identities, key=lambda k: (priority[terms[k]["kind"]], canonical_phrase(terms[k]["definition"])))
        owner = terms[owner_id]
        valid_name = bool(re.fullmatch(r"[a-z][a-z0-9_]*", base))
        for identity in identities:
            term = terms[identity]
            compatible = (valid_name and canonical_phrase(term["definition"]) == canonical_phrase(owner["definition"])
                          and family[term["kind"]] == family[owner["kind"]])
            term["term_id"] = base if compatible else json.dumps(term["definition"], ensure_ascii=False)
            term["ess_declare"] = valid_name and identity == owner_id
            term["declared_in"] = owner["ess_section"] if compatible else None
            term["declaration_term_hash"] = owner_id if compatible else None
    bindings = {rid: {field: terms[identity]["term_id"] for field, identity in own.items()}
                for rid, own in bindings.items()}
    content = {
        "schema_version": 1, "vocabulary_version": VOCABULARY_VERSION,
        "input_sha256": input_sha256, "requirement_count": len(requirements),
        "normalization": "NFKC, whitespace, case only; no automatic synonym merging",
        "declaration_policy": "One declaration per unprefixed name; exact quoted wording for incompatible collisions or invalid identifiers",
        "symbol_count": sum(t["ess_declare"] for t in terms.values()),
        "review_status": "unreviewed", "terms": sorted(terms.values(), key=lambda x: x["term_id"]),
        "requirement_bindings": bindings,
    }
    return {**content, "fingerprint": digest(content)}


def relevant_terms(vocabulary: dict, records: list[dict]) -> list[dict]:
    wanted = {term for record in records
              for term in vocabulary["requirement_bindings"][record["requirement_id"]].values()}
    selected = {}
    for term in vocabulary["terms"]:
        if term["term_id"] in wanted and (term["term_id"] not in selected or term.get("ess_declare", True)):
            selected[term["term_id"]] = term
    return [selected[identifier] for identifier in sorted(selected)]
