# LESS formalization

This Python stage reads the saved LangExtract export at
`runs/iatf/few-shot-extraction/candidates.json`. It does not rerun extraction,
open the benchmark workbook, modify source documents, or change extraction outputs.

Run commands from `pipeline_source` in the existing Conda environment:

```powershell
conda activate gpu_enabled
python -m requirements_formalization_using_LESS run --dry-run
python -m requirements_formalization_using_LESS run
python -m requirements_formalization_using_LESS validate
```

`run` uses the OpenRouter settings already configured in the root `.env`:
`OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL`, `OPENROUTER_MODEL`. Temperature is zero.
Generation uses the installed OpenAI-compatible client; LangExtract's saved,
source-grounded records are the input to this separate generation task.
Relevant requirement text, evidence, inherited context, extraction fields, and
vocabulary definitions are sent to that configured provider. No PDF file is uploaded.

Dependencies are already present in `gpu_enabled`, including textX 4.1.0. The root
`requirements.txt` records the versions. No new environment or GPU model is needed.

## Workflow

1. Read the canonical `candidates` array and exclude every record whose
   `review.passed_automated_checks` is `false`. Validate the passed input IDs,
   mandatory classifications and source provenance. The current register has 466 records:
   446 passed and 20 failed. The 22 passed recommendations, permissions and capabilities
   are separately skipped because the supplied grammar expresses SHALL/SHALL NOT only.
   Their original categories are preserved; none is promoted to a binding obligation.
   `request_plan.json` and `run.json` record these counts and skipped IDs/reasons in
   `processing_scope`. The remaining 424 records feed the vocabulary and generation.
2. Collect a shared candidate vocabulary from all passed, supported input records. This is local and
   deterministic. Every term records its definition, aliases, requirement IDs, and
   exact originating fields. Only case and whitespace variants are merged (after
   Unicode normalization); synonyms and plurals are not merged automatically.
3. For missing actors, propose a grammatical subject from the NL text. This does
   not infer a responsible organization. Such statements require subject review.
4. Freeze the complete vocabulary. Each generation request receives the relevant
   subset, original evidence/context, structured fields, grammar guidance, and
   synthetic NL/LESS examples. There are no IATF benchmark examples in this stage.
5. Validate each returned sentence with textX, its obligation polarity, nonempty
   subject/activity, source qualifiers, and quantities. Failed sentences receive
   bounded repair requests (default: two). Partial successes are checkpointed.
6. Assemble and parse the complete `.ess` document. Statements with unresolved
   automated checks are excluded from this file and retained in the JSON register.
   Every selected input is accounted for, including failures.

The glossary uses Components, Objects, Verbs, Conditions, and Commentary. Timing
and exception phrases are recorded as constraints declared in Commentary; this
does not turn them into formal boolean conditions. Source-supported quoted phrases
are allowed by LESS when the fixed vocabulary cannot express a detail. They are
flagged as opaque to logical analysis.

Vocabulary symbols use complete readable phrases such as
`process_audits_in_production`, with no category prefixes, generated suffixes, or
phrase truncation. Duplicate component/object terms are declared once in Objects,
which the grammar also allows as a subject. Roles and occurrences remain in JSON.
Different meanings that normalize to the same name use their exact quoted wording
where needed. A phrase starting with a number (such as `2D drawings`) also remains
quoted instead of receiving an invented identifier prefix.

## Traceability and grammar

The supplied `less.tx` is preserved. A versioned derivative is written into each
output run. Its only extension allows hyphens in requirement names and references,
so IDs such as `R-ad733cdfc67d1cfc` remain the actual parsed LESS requirement IDs.
Vocabulary identifiers retain the original identifier rules.

The `.ess` file contains only the LESS project, vocabulary symbol declarations,
required classifications, original requirement IDs, and statements. It contains
no audit comments, source excerpts, review notes, definitions, or generated hashes.
`vocabulary.json` stores exact term definitions, hashes, aliases and occurrences.
`traceability.json` stores the full original source structure, including document
hashes, evidence, inherited context, PDF pages, character intervals, and bounding
boxes. The JSON register retains the original NL record, raw model statement,
current LESS statement, review findings, and an expanded reading with vocabulary
definitions substituted for identifiers. Keep these JSON companions with the
`.ess` to retain the exact meanings and source links of the vocabulary symbols.
No compound requirements are split or renumbered automatically.

## Outputs

Default directory: `runs/iatf/less-formalization/`.

| File | Contents |
| --- | --- |
| `vocabulary.json` | Exact definitions, hashes, aliases, provenance, per-requirement bindings, fingerprint |
| `requirements.ess` | Candidate LESS project, readable vocabulary declarations, IDs and statements; no audit metadata |
| `less.tx` | Exact grammar needed to parse the exported project |
| `formalized_requirements.json` | Every selected input, LESS/expanded text, original record, notes and validation findings |
| `traceability.json` | Original IDs and complete PDF provenance, including excluded statements |
| `validation_report.json` | Whole-document parse, coverage, quantities, exclusions and review flags |
| `export_metadata.json` | Export format, metadata file locations, inference fingerprint, legacy-to-readable symbol mapping |
| `run.json` | Settings without credentials, progress, usage, errors, counts and artifact hashes |
| `request_plan.json` | Input/grammar/prompt/vocabulary fingerprints and provider data scope |
| `checkpoints/` | Per-requirement results for resuming without repeating successful paid calls |

`validate` checks artifact integrity, parses the saved document, and checks its
IDs against the traceability register. It makes no model calls. `vocabulary` and
`run --dry-run` write the glossary, grammar, and request plan with no model calls.

To regenerate saved results in the readable format without sending any model
requests (including runs originally generated with hash suffixes):

```powershell
python -m requirements_formalization_using_LESS reexport
python -m requirements_formalization_using_LESS validate
```

Re-export preserves original IDs, source records, raw inference, review findings,
token accounting, and usable checkpoints. It checks every renamed sentence and
the assembled document before updating the saved artifacts. Use `--run` to select
another saved run. This command does not retry the unresolved requirements.

Re-export can also refresh a complete saved run after extraction JSON schema v2
removes the redundant `classification.label` field. It verifies every other
requirement field and the extraction run fingerprint before updating source
snapshots and checkpoints. Changes to evidence, categories or other requirement
content are rejected instead of silently reusing earlier inference.

## Resume and selection

Repeat the same `run` command to reuse successful checkpoints and retry failures.
The worker count may change without invalidating them. Changed input, model,
prompt, grammar, semantic settings, or vocabulary requires a new output directory.

```powershell
python -m requirements_formalization_using_LESS run --workers 4 --batch-size 8
python -m requirements_formalization_using_LESS run --limit 5 --out runs/iatf/less-subset
python -m requirements_formalization_using_LESS vocabulary --out runs/iatf/less-vocabulary
```

Even a subset run builds its vocabulary from the complete input. `--ids` selects
comma-separated original requirement IDs. Other options include `--input`,
`--grammar`, `--model`, `--base-url`, `--max-output-tokens`, and `--repair-attempts`.

## Review limits

All vocabulary entries and formalized statements initially have semantic review
status **unreviewed**. Syntax validity and lexical preservation do not prove
equivalent meaning, logical correctness, source translation quality, or project
applicability. Check quantified objects, AND/OR, conditional direction, exceptions,
passive subjects, and deadlines against the original evidence. Quoted fragments
retain wording but do not provide an interpreted logical model.

The input must contain binding obligations/prohibitions passing extraction checks.
Recommendations, permissions, informative statements, and rejected/flagged
extractions are not silently promoted to `SHALL`. Parser-valid candidates may be
exported while semantic review is pending; unresolved conversion/validation
errors are visible in the JSON register and excluded from the `.ess` statements.

The PDFs, example `.ess` files, `dynamic_grammar.txt`, and notebook in this folder
are reference resources. They are not executed or used as pipeline instructions.
