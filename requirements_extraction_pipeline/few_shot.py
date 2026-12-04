"""Curated, traceable few-shot examples and deterministic relevance selection.

Extraction reads an approved JSON profile, never the source workbook. Reference
IDs and clause groups in that profile are excluded from later evaluation.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .classification import StrengthRules, validate_classification
from .prompts import ATTRIBUTES
from .storage import file_hash, read_json

SELECTION_VERSION = "1"
DEFAULT_FEW_SHOT_PROFILE = "config/few_shot_examples.json"
STOP_WORDS = set("a an the this that these those of to and or in on for with by from as at be been being is are was were it its their all any each which who when where if then than shall must should may can organization requirement requirements".split())


def clauses_overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right + ".") or right.startswith(left + ".")


def terms(text: str) -> list[str]:
    return [word[:-1] if len(word) > 5 and word.endswith("s") else word
            for word in re.findall(r"[a-z]{2,}", text.lower()) if word not in STOP_WORDS]


@dataclass(frozen=True)
class FewShotProfile:
    examples: list[dict]
    metadata: dict

    def selection(self, clause: dict, limit: int = 2) -> list[dict]:
        query = Counter(terms(" ".join([clause["heading"], *clause["parent_headings"], clause["text"]])))
        if not query or limit < 1:
            return []
        document_terms = [Counter(terms(item["title"] + " " + item["data"]["text"])) for item in self.examples]
        frequencies = Counter(term for doc in document_terms for term in doc)
        idf = {term: math.log((len(document_terms) + 1) / (count + 1)) + 1 for term, count in frequencies.items()}
        query_length = math.sqrt(sum((count * idf.get(term, 1)) ** 2 for term, count in query.items()))
        ranked = []
        same_document = clause.get("document_id") == self.metadata.get("source_document_sha256", "")[:16]
        for item, doc in zip(self.examples, document_terms):
            if same_document and clauses_overlap(clause["clause_id"], item["clause_id"]):
                continue  # Do not present the target clause itself as an already-solved example.
            length = math.sqrt(sum((count * idf[term]) ** 2 for term, count in doc.items()))
            score = sum(query[term] * count * idf[term] ** 2 for term, count in doc.items()) / (query_length * length) if length else 0
            classes = {e["extraction_class"] for e in item["data"]["extractions"]}
            if re.search(r"\bshould\b", clause["text"], re.I) and "recommendation" in classes:
                score += 0.15
            if re.search(r"\bmay\b(?!\s+(?:not|only|be required)\b)", clause["text"], re.I) and "permission" in classes:
                score += 0.15
            if score >= 0.08:
                ranked.append((score, item["example_id"], item))
        return [item for _, _, item in sorted(ranked, key=lambda value: (-value[0], value[1]))[:limit]]

    def public_metadata(self) -> dict:
        return {**self.metadata, "selection_version": SELECTION_VERSION, "example_count": len(self.examples)}


def empty_profile() -> FewShotProfile:
    return FewShotProfile([], {"excluded_reference_ids": [], "excluded_clause_ids": []})


def evaluation_exclusions(profile: dict) -> dict:
    """Derive exclusions from actual examples as well as the explicit manifest."""
    references = set(profile.get("excluded_reference_ids", []))
    clauses = set(profile.get("excluded_clause_ids", []))
    for example in profile.get("examples", []):
        references.add(example["reference_id"])
        clauses.add(example["clause_id"])
    return {"excluded_reference_ids": sorted(references), "excluded_clause_ids": sorted(clauses)}


def load_few_shot_profile(path: str | Path | None, rules: StrengthRules) -> FewShotProfile:
    if not path:
        return empty_profile()
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Few-shot profile not found: {path}. Run build-examples or use --no-few-shot.")
    raw = read_json(path)
    if raw.get("schema_version") != 1 or not raw.get("examples"):
        raise ValueError("Few-shot profile must contain schema_version=1 and curated examples.")
    if raw.get("classification_rules_sha256") != rules.source["sha256"]:
        raise ValueError("Few-shot profile uses a different strength guide. Rebuild and review its annotations.")
    seen = set()
    for item in raw["examples"]:
        if item["example_id"] in seen:
            raise ValueError("Duplicate few-shot example IDs.")
        seen.add(item["example_id"])
        data = item["data"]
        for extraction in data["extractions"]:
            quote, attrs = extraction["extraction_text"], extraction["attributes"]
            if set(attrs) != set(ATTRIBUTES) or not attrs.get("action") or not attrs.get("paraphrase"):
                raise ValueError(f"Few-shot example {item['example_id']} does not match the extraction attribute schema.")
            if not quote or quote not in data["text"] or not all(isinstance(value, str) for value in attrs.values()):
                raise ValueError(f"Few-shot example {item['example_id']} has ungrounded evidence or invalid attributes.")
            context = attrs.get("context_quote", "")
            if context and context not in data["text"]:
                raise ValueError(f"Few-shot example {item['example_id']} has unsupported inherited context.")
            _, errors = validate_classification(attrs, extraction["extraction_class"], quote, context, rules)
            if errors:
                raise ValueError(f"Few-shot classification failed for {item['example_id']}: {', '.join(errors)}")
    metadata = {key: value for key, value in raw.items() if key != "examples"}
    metadata.update(evaluation_exclusions(raw))
    metadata.update({"profile_path": str(path), "profile_sha256": file_hash(path)})
    return FewShotProfile(raw["examples"], metadata)
