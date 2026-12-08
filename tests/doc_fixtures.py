"""Build small PDF and DOCX files in memory for parser tests (no binary fixtures in the repo)."""

from __future__ import annotations

import io


def make_pdf(pages: list[list[str]]) -> bytes:
    """A valid PDF with one text line per entry (Helvetica, ASCII), one page per list."""
    objs: list[str] = ["<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>")
    font_ref = 3 + 2 * len(pages)
    for i, lines in enumerate(pages):
        ops = " ".join(f"({ln}) Tj 0 -16 Td" for ln in lines)
        content = f"BT /F1 12 Tf 72 720 Td {ops} ET"
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font_ref} 0 R >> >> >>"
        )
        objs.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = b"%PDF-1.4\n"
    offsets = []
    for n, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def make_docx() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph("Jan Kowalski", style="Title")
    doc.add_heading("Experience", level=1)
    doc.add_paragraph("Lead AI Engineer at Fintera, building retrieval systems with pgvector.")
    doc.add_paragraph("Shipped an MCP platform with 14 tools", style="List Bullet")
    doc.add_paragraph("Cut handling time by 32%", style="List Bullet")
    doc.add_heading("Skills", level=1)
    table = doc.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Skill", "Years"
    table.rows[1].cells[0].text, table.rows[1].cells[1].text = "Python | FastAPI", "8"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
