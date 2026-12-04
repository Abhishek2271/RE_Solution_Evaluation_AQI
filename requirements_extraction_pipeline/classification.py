"""Load the user-approved strength table from PowerPoint and validate classifications.

Only the classification table is read. Slide text is never executed as instructions.
This module has no workbook dependency and makes no network calls.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from .storage import file_hash

DEFAULT_STRENGTH_GUIDE = "source/requirement_strength.pptx"
CLASSIFICATION_VERSION = "1"
HEADERS = ["Category", "Requirement strength", "Terms / wording", "Interpretation", "Requirement type"]
NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}

# Stable machine identifiers. Names, strengths, cues and interpretations come from the deck.
CATEGORY_MAPPINGS = {
    "Binding obligation": ("binding_obligation", "requirement", ("shall",)),
    "Usually required / context-dependent": ("context_dependent", "context_dependent_requirement", ("context_dependent",)),
    "Recommendation / best practice": ("recommendation", "recommendation", ("should", "should_not")),
    "Permission / optional action": ("permission", "permission", ("may",)),
    "Capability / possibility": ("capability", "informative_statement", ("can",)),
    "Prohibition / restriction": ("prohibition", "requirement", ("shall_not",)),
}


@dataclass(frozen=True)
class StrengthCategory:
    category_id: str
    name: str
    strength: str
    cues: tuple[str, ...]
    interpretation: str
    requirement_type: str
    extraction_class: str
    modalities: tuple[str, ...]


@dataclass(frozen=True)
class StrengthRules:
    categories: dict[str, StrengthCategory]
    source: dict

    def as_dict(self) -> dict:
        return {"classification_version": CLASSIFICATION_VERSION, "source": self.source,
                "categories": {key: asdict(value) for key, value in self.categories.items()}}

    def prompt_text(self) -> str:
        lines = ["Requirement strength policy (use these category IDs):"]
        for category in self.categories.values():
            lines.append(
                f"- {category.category_id}: {category.name}; strength={category.strength}; "
                f"type={category.requirement_type}; extraction_class={category.extraction_class}; "
                f"modality={','.join(category.modalities)}. Wording: {', '.join(category.cues)}. "
                f"Interpretation: {category.interpretation}"
            )
        return "\n".join(lines)


def load_strength_rules(path: str | Path = DEFAULT_STRENGTH_GUIDE) -> StrengthRules:
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Requirement strength guide not found: {path}. Set --strength-guide to its PPTX path.")
    tables = []
    with zipfile.ZipFile(path) as package:
        for name in package.namelist():
            match = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)
            if not match:
                continue
            for table in ET.fromstring(package.read(name)).findall(".//a:tbl", NS):
                rows = [
                    [" ".join("".join(p.itertext()) for p in cell.findall(".//a:p", NS)).strip()
                     for cell in row.findall("a:tc", NS)]
                    for row in table.findall("a:tr", NS)
                ]
                if rows and rows[0] == HEADERS:
                    tables.append((int(match.group(1)), rows[1:]))
    if len(tables) != 1:
        raise ValueError("Expected exactly one strength table with Category/Requirement strength/Terms / wording/Interpretation/Requirement type columns.")
    slide, rows = tables[0]
    categories = {}
    for row in rows:
        if len(row) != len(HEADERS) or row[0] not in CATEGORY_MAPPINGS:
            raise ValueError("Strength guide contains an unsupported category or malformed row. Review its schema mapping.")
        category_id, extraction_class, modalities = CATEGORY_MAPPINGS[row[0]]
        if category_id in categories or not all(row):
            raise ValueError("Strength guide categories must be unique and fully specified.")
        categories[category_id] = StrengthCategory(
            category_id, row[0], row[1], tuple(c.strip() for c in row[2].split(",") if c.strip()),
            row[3], row[4], extraction_class, modalities,
        )
    if len(categories) != len(CATEGORY_MAPPINGS):
        raise ValueError("Strength guide must define all six requirement categories.")
    return StrengthRules(categories, {"file": str(path), "slide": slide, "sha256": file_hash(path)})


def _phrase_matches(phrase: str, text: str):
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(word) for word in phrase.split()) + r"(?!\w)"
    return list(re.finditer(pattern, text, re.I))


def validate_classification(attrs: dict, extraction_class: str, quote: str, context_quote: str,
                            rules: StrengthRules) -> tuple[dict, list[str]]:
    """Check the model category, preserve ambiguous wording for human review.

    Keyword checks are consistency guards, not a replacement for contextual classification.
    """
    category_id = attrs.get("strength_category")
    category = rules.categories.get(category_id) if isinstance(category_id, str) else None
    errors, review_reasons = [], []
    cue = attrs.get("classification_cue", "")
    reason = attrs.get("classification_reason", "")
    if category is None:
        errors.append("unknown_strength_category")
    elif extraction_class != category.extraction_class or attrs.get("modality") not in category.modalities:
        errors.append("strength_category_conflicts_with_class_or_modality")
    if not isinstance(reason, str) or not reason.strip():
        errors.append("missing_classification_reason")
    if not isinstance(cue, str) or not cue.strip():
        errors.append("missing_classification_cue")
    else:
        evidence = [str(quote or ""), str(context_quote or "")]
        occurrences = [(text, match) for text in evidence for match in _phrase_matches(cue, text)]
        if not occurrences:
            errors.append("classification_cue_not_in_evidence")
        else:
            known = [(phrase, spec.category_id) for spec in rules.categories.values() for phrase in spec.cues]
            # This equivalent preserves the pipeline's existing treatment of explicit 'shall not'.
            known.append(("shall not", "prohibition"))
            known.append(("should not", "recommendation"))
            possibilities = []
            for text, occurrence in occurrences:
                containing = [(match.end() - match.start(), key) for phrase, key in known
                              for match in _phrase_matches(phrase, text)
                              if match.start() <= occurrence.start() and match.end() >= occurrence.end()]
                longest = max((length for length, _ in containing), default=0)
                possibilities.append({key for length, key in containing if length == longest})
            supported = [keys for keys in possibilities if category_id in keys]
            if any(possibilities) and not supported:
                errors.append("strength_category_conflicts_with_wording")
            elif not any(possibilities):
                review_reasons.append("wording_not_listed_in_strength_guide")
            if any(len(keys) > 1 for keys in supported):
                review_reasons.append("wording_has_multiple_strength_categories")
    if category_id == "context_dependent":
        review_reasons.append("context_dependent_requirement")
    result = {
        "strength_category_id": category_id, "strength_category": category.name if category else "",
        "requirement_strength": category.strength if category else "",
        "requirement_type": category.requirement_type if category else "",
        "classification_cue": cue, "classification_reason": reason,
        "classification_review_required": bool(errors or review_reasons),
        "classification_review_reasons": sorted(set(review_reasons)),
        "classification_rules_sha256": rules.source["sha256"],
    }
    return result, errors
