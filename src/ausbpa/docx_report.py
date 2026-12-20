"""Convert the Markdown that report.py produces into a Word document.

Handles only what our reports use: '#'/'##' headings, pipe tables, '**bold**' and
'_italic_' spans, '---' rules and plain paragraphs.
"""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.shared import Pt

_SPAN = re.compile(r"(\*\*[^*]+\*\*|_[^_]+_)")


def _add_runs(paragraph, text: str) -> None:
    for part in _SPAN.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            paragraph.add_run(part[2:-2]).bold = True
        elif part.startswith("_") and part.endswith("_") and len(part) > 2:
            paragraph.add_run(part[1:-1]).italic = True
        else:
            paragraph.add_run(part)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def markdown_to_docx(markdown: str, path: Path) -> Path:
    doc = Document()
    doc.styles["Normal"].font.size = Pt(10)
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                if not re.fullmatch(r"\|[\s|:-]+\|", lines[i].strip()):
                    rows.append(_cells(lines[i]))
                i += 1
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))
            table.style = "Light Grid Accent 1"
            for r, row in enumerate(rows):
                for c, text in enumerate(row[: len(rows[0])]):
                    cell = table.cell(r, c)
                    cell.text = ""
                    _add_runs(cell.paragraphs[0], text)
                    if r == 0:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
            continue
        if line.startswith("# "):
            doc.add_heading(line[2:], level=0)
        elif line.startswith("## "):
            doc.add_heading(line[3:], level=1)
        elif line.strip() and line.strip() != "---":
            _add_runs(doc.add_paragraph(), line.rstrip(" "))
        i += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def write_report(markdown: str, path: Path) -> Path:
    """Write Markdown, or DOCX when the path ends in .docx."""
    if path.suffix.lower() == ".docx":
        return markdown_to_docx(markdown, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    return path
