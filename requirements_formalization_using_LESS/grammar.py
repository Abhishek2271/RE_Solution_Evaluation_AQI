"""LESS parsing and serialization; the supplied grammar is never overwritten."""

from __future__ import annotations

import re
import threading
from pathlib import Path

from textx import TextXError, metamodel_from_str

GRAMMAR_EXTENSION_VERSION = "traceable-requirement-id-v1"
REQUIREMENT_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
_GRAMMAR_COMPILE_LOCK = threading.Lock()


def traceable_grammar(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    target = "'Requirement:' name=ERID"
    reference = "[Requirement | ERID]"
    if text.count(target) != 1 or text.count(reference) != 1:
        raise ValueError("Unsupported LESS grammar layout; review the requirement-ID extension.")
    text = text.replace(target, "'Requirement:' name=RequirementID").replace(
        reference, "[Requirement | RequirementID]")
    return ("// " + GRAMMAR_EXTENSION_VERSION + ": requirement names/references permit hyphens.\n"
            + text + "\nRequirementID: /[A-Za-z_][A-Za-z0-9_-]*/;\n")


ESS_EXPORT_VERSION = "3"


def vocabulary_sections(vocabulary: dict) -> str:
    groups = {name: [] for name in ["Components", "Objects", "Verbs", "Conditions", "Commentary"]}
    declared = set()
    for term in vocabulary["terms"]:
        if not term.get("ess_declare", True):
            continue
        identifier = term["term_id"]
        if not re.fullmatch(r"[a-z][a-z0-9_]*", identifier):
            raise ValueError("Unsafe vocabulary identifier.")
        if identifier in declared:
            raise ValueError("Duplicate vocabulary declaration.")
        declared.add(identifier)
        # Definitions, hashes, aliases and provenance live in vocabulary.json.
        groups[term["ess_section"]].append(identifier)
    parts = ["RequirementClassification: [binding_obligation, prohibition]"]
    for section, entries in groups.items():
        if entries:
            parts.append(section + ": [\n        " + ",\n        ".join(entries) + "\n    ]")
    return ",\n    ".join(parts)


def specification(vocabulary: dict, records: list[dict], *, project: str = "IATF_Requirements") -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", project):
        raise ValueError("Invalid LESS project identifier.")
    blocks = []
    for result in records:
        identifier = result["requirement_id"]
        if not REQUIREMENT_ID.fullmatch(identifier):
            raise ValueError("Requirement ID cannot be represented by the traceable grammar.")
        details = [f"Requirement: {identifier}",
                   "RequirementClassification: " + result["original"]["classification"]["category"],
                   "{\n    " + result["less"] + "\n}"]
        blocks.append("\n".join(details))
    # The optional Requirements section is omitted for an empty candidate set.
    requirements = ",\n    Requirements: [\n" + ",\n\n".join(blocks) + "\n    ]" if blocks else ""
    return f"Project {project} {{\n    {vocabulary_sections(vocabulary)}{requirements}\n}}\n"


class LessValidator:
    def __init__(self, grammar: str, vocabulary: dict):
        # textX 4.1 shares its grammar-language parser across metamodel builds.
        # Compile serially; each worker then owns an independent model parser.
        with _GRAMMAR_COMPILE_LOCK:
            self.metamodel = metamodel_from_str(grammar)
        self.vocabulary = vocabulary

    def parse(self, text: str, expected_ids: list[str] | None = None):
        model = self.metamodel.model_from_str(text)
        identifiers = [item.name for item in model.requirements]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Duplicate LESS requirement IDs.")
        if expected_ids is not None and identifiers != expected_ids:
            raise ValueError("LESS requirement IDs/order differ from the traceability register.")
        return model

    def validate_statement(self, record: dict, statement: str) -> list[str]:
        if not isinstance(statement, str) or not statement.strip():
            return ["empty_less_statement"]
        if any(token in statement for token in ("{", "}", "/*", "*/", "Requirement:", "\x00")):
            return ["unexpected_document_structure_in_statement"]
        candidate = {"requirement_id": record["requirement_id"], "original": record, "less": statement}
        # A single-statement parse only needs terms actually mentioned in it.
        # The complete frozen vocabulary is still checked in the final document.
        tokens = set(re.findall(r"\b[a-z][a-z0-9_]*\b", statement))
        subset = {**self.vocabulary, "terms": [t for t in self.vocabulary["terms"] if t["term_id"] in tokens]}
        try:
            model = self.parse(specification(subset, [candidate]), [record["requirement_id"]])
        except TextXError as exc:
            # Parser diagnostics are local model-output errors, not provider exceptions.
            detail = str(getattr(exc, "message", ""))[:350]
            return [f"{type(exc).__name__}:line={getattr(exc, 'line', None)}:column={getattr(exc, 'col', None)}:{detail}"]
        except ValueError:
            return ["invalid_requirement_structure"]
        spec = model.requirements[0].req.specification
        errors = []
        if not spec.subject:
            errors.append("missing_subject")
        if spec.activity is None or not str(spec.activity).strip():
            errors.append("missing_activity")
        expected_negative = record["classification"]["category"] == "prohibition"
        if ("".join(spec.obligation.split()) == "SHALLNOT") != expected_negative:
            errors.append("obligation_polarity_changed")
        return errors
