from __future__ import annotations

from docx import Document

from ausbpa.docx_report import write_report

MD = """# Building performance assessment: demo

**Location:** Sydney
## Annual energy performance

| Metric | Value |
|---|---|
| Energy use intensity | 77.0 kWh/m2.yr |
| Peak | 47.3 W/m2 |

---
_Disclaimer: not a compliance certificate._
"""


def test_markdown_report_converts_to_docx(tmp_path):
    path = write_report(MD, tmp_path / "r.docx")
    doc = Document(str(path))
    assert len(doc.tables) == 1
    table = doc.tables[0]
    assert len(table.rows) == 3 and table.cell(1, 1).text == "77.0 kWh/m2.yr"
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "Annual energy performance" in text and "not a compliance certificate" in text
    assert "**" not in text and "|" not in text
