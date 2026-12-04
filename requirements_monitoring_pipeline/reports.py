"""Single JSON change register, HTML redlines and a Python Excel review view."""
from __future__ import annotations

import html
import math
from pathlib import Path
from requirements_extraction_pipeline.storage import write_json, write_text
from .context import CHANGE_COLUMNS


def redline(row, side):
    clause = row[side]
    if not clause:
        return "<em>Absent</em>"
    text = clause["text"]
    prefix, tag = ("old", "del") if side == "before" else ("new", "ins")
    result, position = [], 0
    for change in row["text_changes"]:
        start, end = change[prefix + "_start"], change[prefix + "_end"]
        result.append(html.escape(text[position:start]))
        if end > start:
            result.append(f"<{tag}>" + html.escape(text[start:end]) + f"</{tag}>")
        position = end
    result.append(html.escape(text[position:]))
    return "".join(result)


def export_html(report: dict, path: Path):
    e = lambda value: html.escape(str(value), quote=True)
    summary = report["summary"]
    cards = []
    for row in report["clauses"]:
        old, new = row["before"], row["after"]
        links = ", ".join(row["affected_requirement_ids"]) or "None linked"
        annotations = "; ".join(row["review_flags"])
        if row.get("possible_counterparts") or row.get("possible_split_or_merge"):
            annotations += "; Possible renumbering/split/merge: confirm alignment before interpreting additions/removals."
        cards.append(f'<details data-kind="{e(row["change_type"])}"><summary>{e(row.get("change_id", ""))} '
                     f'{e(old["clause_id"] if old else "absent")} → {e(new["clause_id"] if new else "absent")} · '
                     f'{e(row["change_type"])} · {e((new or old)["heading"])}</summary>'
                     f'<p>Match: {e(row["matching"]["method"])} · Review: {e(row["review_status"])}</p>'
                     f'<div class="pair"><section><h3>Previous</h3><pre>{redline(row, "before")}</pre>'
                     f'<p>PDF pages: {e(old["pdf_pages"] if old else [])}</p></section>'
                     f'<section><h3>Current</h3><pre>{redline(row, "after")}</pre>'
                     f'<p>PDF pages: {e(new["pdf_pages"] if new else [])}</p></section></div>'
                     f'<p>{e(annotations)}</p><p>Potentially affected generated requirements: {e(links)}</p>'
                     f'<p>Workbook references: {e(", ".join(row["workbook_reference_ids"]))} · '
                     f'INT: {e(", ".join(row["affected_internal_ids"]))} · Tests: {e(", ".join(row["affected_test_ids"]))}</p>'
                     f'<p>Approval: {e(row["approval_status"])}</p></details>')
    text = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clause changes and requirement impacts</title><style>
body{font:16px/1.5 system-ui;background:#f4f6f8;color:#182632;max-width:1400px;margin:32px auto;padding:0 24px}
h1{font-size:28px}h3{margin:0 0 8px}details{background:white;border:1px solid #cbd5df;border-radius:6px;padding:16px;margin:12px 0}
summary{font-weight:600;cursor:pointer}.pair{display:grid;grid-template-columns:1fr 1fr;gap:24px}section{min-width:0}
pre{font:14px/1.6 system-ui;white-space:pre-wrap;overflow-wrap:anywhere}del{background:#fce8e6;color:#922020}ins{background:#dcf2df;color:#175529;text-decoration:none}
p{overflow-wrap:anywhere}.metrics{font-weight:600}label{display:inline-block;margin-right:20px}input[type=search]{padding:8px;min-width:280px}
[hidden]{display:none}@media(max-width:800px){.pair{grid-template-columns:1fr}} </style>"""
    text += f'<h1>Clause changes and requirement impacts</h1><p>{e(report["previous"]["version"])} → {e(report["current"]["version"])}</p>'
    text += f'<p class="metrics">{summary["previous_clauses"]} previous clauses · {summary["current_clauses"]} current clauses · {summary["source_changes"]} source changes · {summary["formatting_only"]} formatting changes · {summary["potentially_affected_requirements"]} potentially affected requirements</p>'
    text += '<p>Text comparison only. Normative significance, applicability and proposed impacts require review. No requirement revisions, verification executions or approvals have been performed.</p>'
    text += f'<p>{e(report["input_filter"]["passed_candidates"])} passed requirements considered; {e(report["input_filter"]["excluded_failed_checks"])} failed records excluded. '
    text += '<a href="changes.json">JSON change register</a> · <a href="changes.xlsx">Excel review</a></p>' if report["excel_export"] else '<a href="changes.json">JSON change register</a></p>'
    if report["previous"]["source_sha256"] == report["current"]["source_sha256"]:
        text += '<p><strong>Baseline check: the same PDF was compared with itself. No new edition has been supplied.</strong></p>'
    for warning in report["warnings"]:
        text += f'<p>{e(warning)}</p>'
    text += '<p><label><input id="all" type="checkbox"> Show unchanged clauses</label><input id="search" type="search" aria-label="Filter clauses" placeholder="Search clause, text or requirement ID"></p>'
    text += "\n".join(cards)
    text += """<script>
const all=document.getElementById('all'),search=document.getElementById('search');
function filter(){for(const row of document.querySelectorAll('details')){row.hidden=(!all.checked&&row.dataset.kind==='unchanged')||!row.textContent.toLowerCase().includes(search.value.toLowerCase());}}
all.addEventListener('change',filter);search.addEventListener('input',filter);filter();
</script></html>"""
    write_text(path, text)


def export_xlsx(report: dict, path: Path):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.table import Table, TableStyleInfo
    from openpyxl.utils import get_column_letter
    book = Workbook()
    overview = book.active
    overview.title = "Overview"
    overview.append(["Clause change monitoring", "Value"])
    for key, value in [("Previous version", report["previous"]["version"]), ("Current version", report["current"]["version"]),
                       ("Compared at", report["created_at"]), ("Source changes", report["summary"]["source_changes"]),
                       ("Formatting changes", report["summary"]["formatting_only"]),
                       ("Unchanged clauses", report["summary"]["unchanged"]),
                       ("Passed requirements", report["input_filter"]["passed_candidates"]),
                       ("Excluded failed records", report["input_filter"]["excluded_failed_checks"]),
                       ("Potentially affected requirements", len(report["requirement_impacts"])),
                       ("Previous PDF SHA256", report["previous"]["source_sha256"]), ("Current PDF SHA256", report["current"]["source_sha256"]),
                       ("Baseline PDF", report["previous"]["original_source_path"]), ("Current PDF", report["current"]["original_source_path"]),
                       ("Requirement input", report["input_register"]), ("Reference workbook", report["workbook_context"]["workbook"] or "Not supplied"),
                       ("Assessment", "Potential impact only; qualified review required"), ("Approval", "Proposed; not approved"),
                       ("Verification execution", "Not performed")]:
        overview.append([key, value])
    if report["previous"]["source_sha256"] == report["current"]["source_sha256"]:
        overview.append(["Baseline check", "Same PDF compared with itself; no new edition supplied."])
    for warning in report["warnings"]:
        overview.append(["Review limitation", warning])
    changes = book.create_sheet("05_Changes")
    changes.append(CHANGE_COLUMNS)
    def excerpt(value):
        return value if len(value) <= 1800 else value[:1800] + " … [full text in changes.json and HTML]"
    for row in report["clauses"]:
        if row["change_type"] == "unchanged":
            continue
        old, new = row["before"], row["after"]
        changes.append([row["change_id"], row["change_type"], report["previous"]["source_id"], "Detected " + report["created_at"],
            excerpt(old["text"] if old else "Absent"), excerpt(new["text"] if new else "Absent"),
            row.get("significance", "Whitespace/layout difference; text normalization unchanged."),
            "; ".join(row["affected_requirement_ids"]), "; ".join(row["affected_internal_ids"]), "; ".join(row["affected_test_ids"]),
            "; ".join(row["evidence_to_review"]), "; ".join(row.get("proposed_roles", [])),
            row.get("proposed_process", "No re-extraction proposed for formatting-only differences."), row["approval_status"],
            report["previous"]["original_source_path"], report["current"]["original_source_path"]])
    details = book.create_sheet("Clause_Comparison")
    details.append(["Change ID", "Type", "Previous clause", "Current clause", "Previous heading", "Current heading", "Previous PDF pages", "Current PDF pages", "Removed text", "Added text", "Matching method", "Review flags", "Workbook REQ references"])
    for row in report["clauses"]:
        old, new = row["before"], row["after"]
        details.append([row.get("change_id", ""), row["change_type"], old["clause_id"] if old else "", new["clause_id"] if new else "",
            old["heading"] if old else "", new["heading"] if new else "", ", ".join(map(str, old["pdf_pages"])) if old else "",
            ", ".join(map(str, new["pdf_pages"])) if new else "", excerpt("\n".join(c["old_text"] for c in row["text_changes"] if c["old_text"].strip())),
            excerpt("\n".join(c["new_text"] for c in row["text_changes"] if c["new_text"].strip())), row["matching"]["method"],
            "; ".join(row["review_flags"] + (["Possible split/merge: review alignment"] if row.get("possible_split_or_merge") else [])),
            "; ".join(row["workbook_reference_ids"])])
    impacts = book.create_sheet("Requirement_Impact")
    impacts.append(["Generated requirement ID", "Existing requirement text", "Category", "Source clause", "Change IDs", "Impact reasons", "Current linked clauses", "Status", "Verification", "Approval"])
    for item in report["requirement_impacts"]:
        impacts.append([item["requirement_id"], excerpt(item["text"]), item["classification"]["category"], item["source_clause_id"],
            "; ".join(item["change_ids"]), "; ".join(item["impact_reasons"]), "; ".join(item["new_clause_ids"]), item["status"], item["verification_status"], item["approval_status"]])
    widths = {"Overview": [32, 120], "05_Changes": [27, 30, 12, 26, 110, 110, 65, 70, 30, 30, 70, 42, 65, 26, 60, 60],
              "Clause_Comparison": [27, 28, 18, 18, 48, 48, 18, 18, 100, 100, 38, 55, 30],
              "Requirement_Impact": [30, 110, 25, 18, 35, 44, 22, 34, 22, 27]}
    for sheet in book:
        sheet.sheet_view.showGridLines = False
        sheet.freeze_panes = "C2" if sheet.title != "Overview" else "B2"
        for i, width in enumerate(widths[sheet.title], 1):
            sheet.column_dimensions[get_column_letter(i)].width = width
        for cell in sheet[1]:
            cell.fill = PatternFill("solid", fgColor="243B53")
            cell.font = Font(name="Arial", size=11, bold=True, color="FFFFFF")
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        sheet.row_dimensions[1].height = 32
        for row in sheet.iter_rows(min_row=2):
            lines = 1
            for cell in row:
                if isinstance(cell.value, str):
                    if len(cell.value) > 32767:
                        raise ValueError("Report text exceeds Excel's cell limit; use JSON/HTML.")
                    cell.data_type = "s"
                    width = widths[sheet.title][cell.column - 1]
                    lines = max(lines, sum(max(1, math.ceil(len(part)/(width * 0.9))) for part in cell.value.split("\n")))
                cell.font = Font(name="Arial", size=11, color="182632")
                cell.alignment = Alignment(horizontal="left" if isinstance(cell.value, str) else "right", vertical="top", wrap_text=True)
                if cell.row % 2 == 0:
                    cell.fill = PatternFill("solid", fgColor="F3F6F9")
            sheet.row_dimensions[row[0].row].height = min(409, max(30, lines * 15 + 10))
        if sheet.max_row > 1 and sheet.title != "Overview":
            table = Table(displayName="Monitor" + sheet.title.replace("_", "") + "Table", ref=f"A1:{get_column_letter(sheet.max_column)}{sheet.max_row}")
            table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
            sheet.add_table(table)
    for row in details.iter_rows(min_row=2):
        row[8].font = Font(name="Arial", size=11, color="9C2626", strike=True)
        row[9].font = Font(name="Arial", size=11, color="175529")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    book.save(temporary)
    book.close()
    temporary.replace(path)


def export_report(report: dict, out: Path):
    write_json(out / "changes.json", report)
    export_html(report, out / "review.html")
    if report["excel_export"]:
        export_xlsx(report, out / "changes.xlsx")
