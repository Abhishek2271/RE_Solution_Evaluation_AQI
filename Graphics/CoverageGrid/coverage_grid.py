#!/usr/bin/env python3
"""
coverage_grid.py - Draw the RE task x solution coverage grid (WP3) as a figure.

The script reads two sheets of the evaluation workbook directly:
  * "RE Phase"          (Table 1) for the phases, RIDs and task names
  * "Evaluation Matrix" (Table 3) for each solution's RID list, Direct usability
                        and Technology Maturity
It applies the same rules as the "Coverage Grid" sheet, so the figure and the
sheet always agree. Re-run it whenever the matrix changes.

Maturity classes
  M = mature commercial product or maintained open-source solution
  P = research prototype or POC (Technology Maturity mentions "prototype"/"POC")
  E = enabling component only (Direct usability = "No")

Usage
  python coverage_grid.py eval_r9.xlsx
  python coverage_grid.py eval_r9.xlsx -o fig_coverage.png -o fig_coverage.pdf
  python coverage_grid.py eval_r9.xlsx --order phase --title "Coverage of RE tasks"

Requirements
  pip install openpyxl matplotlib
"""

import argparse
import logging
import re
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from openpyxl import load_workbook

# ---------------------------------------------------------------- settings
COLORS = {
    "M": {"face": "#185FA5", "edge": "#185FA5", "text": "#FFFFFF"},
    "P": {"face": "#85B7EB", "edge": "#85B7EB", "text": "#0C447C"},
    "E": {"face": "#FFFFFF", "edge": "#378ADD", "text": "#185FA5"},
}
EMPTY = "#F1F1EE"
TEXT = "#222222"
MUTED = "#6B6B66"
GAP = "#A32D2D"
SINGLE = "#854F0B"
FONTS = ["Calibri", "Carlito", "Arial", "Liberation Sans", "DejaVu Sans"]

RID_PATTERN = re.compile(r"\b([1-5][A-Z])\b")


# ---------------------------------------------------------------- reading
def clean(text):
    """Collapse whitespace; return '' for empty cells."""
    return " ".join(str(text).split()) if text is not None else ""


def read_tasks(ws):
    """Return [(phase_name, [(rid, task), ...]), ...] from the RE Phase sheet."""
    phases, started = [], False
    for row in ws.iter_rows(values_only=True):
        a, b, c = (clean(v) for v in (row + (None, None, None))[:3])
        if not started:
            started = a == "RID" and c == "Task"   # header row of the task table
            continue
        if not a and b:
            phases.append((b, []))
        elif re.fullmatch(r"[1-5][A-Z]", a):
            if not phases:
                phases.append(("", []))
            name = c[:1].upper() + c[1:]
            phases[-1][1].append((a, name))
    if not phases:
        sys.exit("Could not find the task table (header 'RID' / 'Task') in the RE Phase sheet.")
    return phases


def maturity_class(direct_usability, maturity):
    """Same rule as the Coverage Grid sheet."""
    if direct_usability.lower().startswith("no"):
        return "E"
    m = maturity.lower()
    if "prototype" in m or "poc" in m:
        return "P"
    if "mature" in m:
        return "M"
    return "?"


def read_solutions(ws):
    """Return [{'eid','name','cls','rids'}, ...] from the Evaluation Matrix sheet."""
    rows = list(ws.iter_rows(values_only=True))
    header_idx = next((i for i, r in enumerate(rows) if clean(r[0]) == "Evaluation ID"), None)
    if header_idx is None:
        sys.exit("Could not find the 'Evaluation ID' header in the Evaluation Matrix sheet.")
    cols = {clean(v).lower(): j for j, v in enumerate(rows[header_idx]) if v is not None}
    needed = ["solution", "rid", "direct usability", "technology maturity"]
    missing = [n for n in needed if n not in cols]
    if missing:
        sys.exit(f"Missing column(s) in Evaluation Matrix: {', '.join(missing)}")

    solutions = []
    for r in rows[header_idx + 1:]:
        eid = clean(r[0])
        if not re.fullmatch(r"E\d+", eid):
            continue
        name = clean(r[cols["solution"]])
        short = name.split(" (")[0]                 # "FRET (Formal ...)" -> "FRET"
        rids = sorted(set(RID_PATTERN.findall(clean(r[cols["rid"]]).upper())))
        cls = maturity_class(clean(r[cols["direct usability"]]),
                             clean(r[cols["technology maturity"]]))
        solutions.append({"eid": eid, "name": short, "cls": cls, "rids": rids})
    return solutions


# ---------------------------------------------------------------- checks
def report(phases, solutions):
    """Print consistency warnings and a coverage summary to the console."""
    known = {rid for _, tasks in phases for rid, _ in tasks}
    for s in solutions:
        unknown = [r for r in s["rids"] if r not in known]
        if unknown:
            print(f"Warning: {s['eid']} lists RID(s) not in Table 1: {', '.join(unknown)}")
        if s["cls"] == "?":
            print(f"Warning: {s['eid']} ({s['name']}) could not be classified as M, P or E")

    status = {"Gap": [], "Single mature option": [], "Choice": [], "No mature option": []}
    for _, tasks in phases:
        for rid, name in tasks:
            covering = [s for s in solutions if rid in s["rids"]]
            mature = sum(s["cls"] == "M" for s in covering)
            key = ("Gap" if not covering else "No mature option" if mature == 0
                   else "Single mature option" if mature == 1 else "Choice")
            status[key].append(rid)
    for key, rids in status.items():
        print(f"{key:22s} {len(rids):2d}  {', '.join(rids)}")


# ---------------------------------------------------------------- drawing
def order_solutions(solutions, phases, mode):
    """'table' keeps Table 3 order; 'phase' sorts by earliest task covered."""
    if mode == "table":
        return solutions
    position = {rid: i for i, rid in enumerate(r for _, t in phases for r, _ in t)}
    rank = {"E": 0, "P": 1, "M": 2, "?": 3}
    return sorted(solutions, key=lambda s: (
        min((position.get(r, 999) for r in s["rids"]), default=999),
        rank[s["cls"]], s["eid"]))


def draw(phases, solutions, outputs, cell=0.30, fontsize=8, title=None, dpi=300):
    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = FONTS

    n = len(solutions)
    char_units = 0.55 * fontsize / 72 / cell     # approx. width of one character in cell units
    longest_label = max(len(f"{rid}  {t}") for _, ts in phases for rid, t in ts)
    longest_name = max(len(s["name"]) for s in solutions)
    label_w = longest_label * char_units + 0.6
    header_h = longest_name * char_units + 1.6
    count_w = 2.2
    rows = sum(1 + len(ts) for _, ts in phases)
    legend_h = 2.2

    width_u = label_w + n + 0.3 + count_w
    height_u = header_h + rows + legend_h
    fig, ax = plt.subplots(figsize=(width_u * cell, height_u * cell))
    ax.set_xlim(0, width_u)
    ax.set_ylim(height_u, 0)                     # y grows downward
    ax.set_aspect("equal")
    ax.axis("off")
    x0 = label_w
    xc = x0 + n + 0.3                            # count column

    # header: rotated solution names, E-IDs, class row
    for j, s in enumerate(solutions):
        cx = x0 + j + 0.5
        ax.text(cx, header_h - 1.35, s["name"], rotation=90, ha="center", va="bottom",
                fontsize=fontsize, color=TEXT)
        ax.text(cx, header_h - 0.95, s["eid"], ha="center", va="center",
                fontsize=fontsize - 2, color=MUTED)
        c = COLORS.get(s["cls"], COLORS["E"])
        ax.add_patch(Rectangle((x0 + j + 0.08, header_h - 0.72), 0.84, 0.6,
                               facecolor=c["face"], edgecolor=c["edge"], lw=0.8))
    ax.text(x0 - 0.2, header_h - 0.42, "Solution class", ha="right", va="center",
            fontsize=fontsize, color=MUTED)
    ax.text(xc + count_w / 2, header_h - 0.42, "Mature\noptions", ha="center", va="center",
            fontsize=fontsize - 1, color=MUTED, linespacing=1.0)

    # body
    y = header_h
    for phase, tasks in phases:
        ax.plot([0, xc + count_w], [y + 0.08, y + 0.08], color="#CCCCC6", lw=0.6)
        ax.text(0, y + 0.6, phase, ha="left", va="center", fontsize=fontsize,
                fontweight="bold", color=TEXT)
        y += 1
        for rid, task in tasks:
            ax.text(0, y + 0.5, rid, ha="left", va="center", fontsize=fontsize,
                    color=MUTED, family="monospace")
            ax.text(3.2 * char_units + 0.2, y + 0.5, task, ha="left", va="center",
                    fontsize=fontsize, color=TEXT)
            mature = 0
            for j, s in enumerate(solutions):
                covered = rid in s["rids"]
                c = COLORS.get(s["cls"], COLORS["E"])
                ax.add_patch(Rectangle((x0 + j + 0.08, y + 0.08), 0.84, 0.84,
                                       facecolor=c["face"] if covered else EMPTY,
                                       edgecolor=c["edge"] if covered else EMPTY, lw=0.8))
                if covered:
                    mature += s["cls"] == "M"
            total = sum(rid in s["rids"] for s in solutions)
            label, color, weight = str(mature), TEXT, "normal"
            if total == 0:
                label, color, weight = "gap", GAP, "bold"
            elif mature == 1:
                color = SINGLE
            ax.text(xc + count_w / 2, y + 0.5, label, ha="center", va="center",
                    fontsize=fontsize, color=color, fontweight=weight)
            y += 1

    # legend
    y += 0.8
    items = [("M", "Mature (commercial or maintained OSS)"),
             ("P", "Prototype / POC"),
             ("E", "Enabling component only")]
    x = 0
    for cls, text in items:
        c = COLORS[cls]
        ax.add_patch(Rectangle((x, y), 0.7, 0.7, facecolor=c["face"], edgecolor=c["edge"], lw=0.8))
        ax.text(x + 0.95, y + 0.35, text, ha="left", va="center", fontsize=fontsize, color=MUTED)
        x += 2.0 + len(text) * char_units * 1.1
    ax.text(0, y + 1.3, "Mature options = number of mature solutions covering the task; "
            "gap = no solution of any class.", ha="left", va="center",
            fontsize=fontsize - 1, color=MUTED)

    if title:
        fig.suptitle(title, fontsize=fontsize + 3, x=0.02, ha="left")
    for path in outputs:
        fig.savefig(path, dpi=dpi, bbox_inches="tight", pad_inches=0.05)
        print(f"Saved {path}")
    plt.close(fig)


# ---------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description="Draw the RE task x solution coverage grid.")
    p.add_argument("workbook", help="evaluation workbook, e.g. eval_r9.xlsx")
    p.add_argument("-o", "--output", action="append",
                   help="output file (.png, .pdf, .svg); repeat for several formats")
    p.add_argument("--order", choices=["table", "phase"], default="table",
                   help="'table' = Table 3 order (default); 'phase' = sorted by earliest task covered")
    p.add_argument("--title", default=None, help="optional figure title")
    p.add_argument("--cell", type=float, default=0.30, help="cell size in inches (default 0.30)")
    p.add_argument("--fontsize", type=float, default=8, help="base font size in pt (default 8)")
    p.add_argument("--dpi", type=int, default=300, help="resolution for PNG output (default 300)")
    args = p.parse_args()

    wb = load_workbook(args.workbook, read_only=True, data_only=True)
    for sheet in ("RE Phase", "Evaluation Matrix"):
        if sheet not in wb.sheetnames:
            sys.exit(f"Sheet '{sheet}' not found in {args.workbook}")
    phases = read_tasks(wb["RE Phase"])
    solutions = order_solutions(read_solutions(wb["Evaluation Matrix"]), phases, args.order)

    report(phases, solutions)
    draw(phases, solutions, args.output or ["coverage_grid.png", "coverage_grid.pdf"],
         cell=args.cell, fontsize=args.fontsize, title=args.title, dpi=args.dpi)


if __name__ == "__main__":
    main()
