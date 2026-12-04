"""One JSON requirement register and a human-readable view of that register."""

from __future__ import annotations

import html
from pathlib import Path

from .storage import write_text
from .json_export import export_json_files, read_candidates


def export_register(records: list[dict], out: Path, *, run_metadata: dict | None = None,
                    source_manifest: dict | None = None) -> dict:
    result = export_json_files(records, out, run_metadata=run_metadata, source_manifest=source_manifest)
    _, candidates = read_candidates(out / "candidates.json")
    e = lambda value: html.escape(str(value), quote=True)
    cards = []
    for record in candidates:
        source, classification, review = record["source"], record["classification"], record["review"]
        reasons = "".join(f"<li>{e(reason['reason'])} <code>{e(reason['code'])}</code></li>"
                          for reason in review["failure_reasons"])
        cards.append(
            f"<article><h2>{e(source['clause_id'])}: {e(record['text'])}</h2>"
            f"<p>{e(record['requirement_id'])} · PDF pages {e(source['pdf_pages'])}</p>"
            f"<p>Category: {e(classification['category'])} · Strength: {e(classification['strength'])}</p>"
            f"<p>Passed automated checks: <strong>{str(review['passed_automated_checks']).lower()}</strong></p>"
            f"<ul>{reasons}</ul><p>Wording: {e(classification['cue'])} · {e(classification['reason'])}</p>"
            f"<blockquote>{e(source['evidence_text'])}</blockquote>"
            f"<p>Inherited context: {e(source['context_quote'])}</p>"
            f"<p>Condition: {e(record['attributes']['condition'])} · Exception: {e(record['attributes']['exception'])}</p>"
            f"<p>Review status: {e(review['status'])}</p></article>"
        )
    write_text(out / "review.html", """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Requirements review</title>
<style>body{font:16px/1.5 system-ui;max-width:1050px;margin:40px auto;padding:0 24px;color:#182632;background:#f4f6f8}
article{background:white;padding:20px 24px;border:1px solid #cbd5df;border-radius:8px;margin:20px 0}
h2{font-size:19px}blockquote{white-space:pre-wrap;border-left:4px solid #3278a8;padding-left:16px;margin-left:0}
p,li{overflow-wrap:anywhere}</style><h1>Requirements review</h1>
<p>This view shows every record in candidates.json, the single extraction requirement register.
Only records with review.passed_automated_checks = true are eligible for later processing.
Passing automated checks does not establish semantic approval. Page numbers refer to PDF pages.</p>
""" + f"<p>{result['candidates']} total · {result['eligible']} passed · {result['excluded']} excluded from later processing</p>"
               + "\n".join(cards) + "</html>")
    return result
