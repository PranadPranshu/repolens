"""Build docs/RepoLens_Submission_Report.docx and .pdf from docs/submission_report.md.

Not part of the application. It needs python-docx, reportlab and pypdf, which are deliberately
NOT in requirements.txt. Install them in a separate environment:

    python -m venv /tmp/docvenv && /tmp/docvenv/bin/pip install python-docx reportlab pypdf
    /tmp/docvenv/bin/python docs/build_report.py

It supports a small Markdown subset: # / ## headings, paragraphs, nested "-" bullets,
"1." lists, pipe tables, ``` code blocks, **bold**, *italic*, `code` and [links](url).
Both outputs use A4, 2.0 cm margins and Arial 11 pt body text. The PDF is rendered
independently with the same font and metrics, so it is a close preview of the DOCX,
not a rendering of it. Google Docs may paginate slightly differently.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

DOCS = Path(__file__).resolve().parent
SRC = DOCS / "submission_report.md"
OUT_DOCX = DOCS / "RepoLens_Submission_Report.docx"
OUT_PDF = DOCS / "RepoLens_Submission_Report.pdf"

BODY_PT, SMALL_PT, CODE_PT, H1_PT, TITLE_PT = 11, 9.5, 8.5, 13, 15.5
MARGIN_CM = 2.0
LINE = 1.12


# ------------------------------------------------------------------ parsing

def parse(md: str) -> list[tuple]:
    """-> blocks: ('title', t) ('h', t) ('p', t) ('li', level, ordered, t) ('table', rows) ('code', t)"""
    blocks, lines, i = [], md.splitlines(), 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            j = i + 1
            while not lines[j].startswith("```"):
                j += 1
            blocks.append(("code", "\n".join(lines[i + 1:j])))
            i = j + 1
        elif line.startswith("# "):
            blocks.append(("title", line[2:].strip())); i += 1
        elif line.startswith("## "):
            blocks.append(("h", line[3:].strip())); i += 1
        elif line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            blocks.append(("table", rows))
        elif re.match(r"\s*(- |\d+\. )", line):
            indent = len(line) - len(line.lstrip())
            ordered = bool(re.match(r"\s*\d+\. ", line))
            text = re.sub(r"^\s*(- |\d+\. )", "", line)
            blocks.append(("li", indent // 2, ordered, text)); i += 1
        else:
            para = [line.strip()]
            i += 1
            while i < len(lines) and lines[i].strip() and not re.match(r"\s*(- |\d+\. |\||#|```)", lines[i]):
                para.append(lines[i].strip()); i += 1
            blocks.append(("p", " ".join(para)))
    return blocks


TOKEN = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`|\[[^\]]+\]\([^)]+\))")


def inline_tokens(text: str):
    """Yield (kind, text, url) with kind in plain|bold|italic|code|link."""
    for part in TOKEN.split(text):
        if not part:
            continue
        if part.startswith("**"):
            yield "bold", part[2:-2], None
        elif part.startswith("`"):
            yield "code", part[1:-1], None
        elif part.startswith("["):
            label, url = re.match(r"\[([^\]]+)\]\(([^)]+)\)", part).groups()
            yield "link", label, url
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            yield "italic", part[1:-1], None
        else:
            yield "plain", part, None


# ------------------------------------------------------------------ DOCX

def build_docx(blocks: list[tuple]) -> None:
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    sec = doc.sections[0]
    sec.page_height, sec.page_width = Cm(29.7), Cm(21.0)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(MARGIN_CM))
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(BODY_PT)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = LINE

    def add_link(paragraph, label, url, size):
        rel = paragraph.part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                                       is_external=True)
        link = OxmlElement("w:hyperlink"); link.set(qn("r:id"), rel)
        run = OxmlElement("w:r"); rpr = OxmlElement("w:rPr")
        color = OxmlElement("w:color"); color.set(qn("w:val"), "1155CC"); rpr.append(color)
        u = OxmlElement("w:u"); u.set(qn("w:val"), "single"); rpr.append(u)
        sz = OxmlElement("w:sz"); sz.set(qn("w:val"), str(int(size * 2))); rpr.append(sz)
        run.append(rpr); t = OxmlElement("w:t"); t.text = label; t.set(qn("xml:space"), "preserve")
        run.append(t); link.append(run); paragraph._p.append(link)

    def fill(paragraph, text, size=BODY_PT, bold=False):
        for kind, t, url in inline_tokens(text):
            if kind == "link":
                add_link(paragraph, t, url, size); continue
            run = paragraph.add_run(t)
            run.font.size = Pt(size)
            run.bold = bold or kind == "bold"
            run.italic = kind == "italic"
            if kind == "code":
                run.font.name = "Courier New"; run.font.size = Pt(size - 1)

    def shade(cell, hex_color):
        tcpr = cell._tc.get_or_add_tcPr(); shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear"); shd.set(qn("w:fill"), hex_color); tcpr.append(shd)

    for block in blocks:
        kind = block[0]
        if kind == "title":
            p = doc.add_paragraph(); r = p.add_run(block[1]); r.bold = True; r.font.size = Pt(TITLE_PT)
            p.paragraph_format.space_after = Pt(6)
        elif kind == "h":
            p = doc.add_paragraph(); r = p.add_run(block[1]); r.bold = True; r.font.size = Pt(H1_PT)
            r.font.color.rgb = RGBColor(0x1F, 0x3A, 0x5F)
            p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(7), Pt(3)
            p.paragraph_format.keep_with_next = True
        elif kind == "p":
            fill(doc.add_paragraph(), block[1])
        elif kind == "li":
            _, level, ordered, text = block
            style = ("List Number" if ordered else "List Bullet") + (f" {level + 1}" if level else "")
            p = doc.add_paragraph(style=style)
            p.paragraph_format.space_after = Pt(1)
            fill(p, text)
        elif kind == "code":
            table = doc.add_table(rows=1, cols=1); cell = table.rows[0].cells[0]; shade(cell, "F3F4F6")
            p = cell.paragraphs[0]; p.paragraph_format.line_spacing = 1.0; p.paragraph_format.space_after = Pt(0)
            r = p.add_run(block[1]); r.font.name = "Courier New"; r.font.size = Pt(CODE_PT)
            doc.add_paragraph().paragraph_format.space_after = Pt(0)
        elif kind == "table":
            rows = block[1]
            table = doc.add_table(rows=len(rows), cols=len(rows[0])); table.style = "Table Grid"
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            for r_i, row in enumerate(rows):
                for c_i, text in enumerate(row):
                    cell = table.rows[r_i].cells[c_i]
                    p = cell.paragraphs[0]; p.paragraph_format.space_after = Pt(0); p.paragraph_format.line_spacing = 1.0
                    fill(p, text, size=SMALL_PT, bold=r_i == 0)
                    if r_i == 0:
                        shade(cell, "E8EEF6")
            doc.add_paragraph().paragraph_format.space_after = Pt(0)
    doc.save(OUT_DOCX)


# ------------------------------------------------------------------ PDF preview

def build_pdf(blocks: list[tuple]) -> int:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

    fonts = Path("/System/Library/Fonts/Supplemental")
    pdfmetrics.registerFont(TTFont("Arial", str(fonts / "Arial.ttf")))
    pdfmetrics.registerFont(TTFont("Arial-Bold", str(fonts / "Arial Bold.ttf")))
    pdfmetrics.registerFont(TTFont("Arial-Italic", str(fonts / "Arial Italic.ttf")))
    pdfmetrics.registerFont(TTFont("Arial-BoldItalic", str(fonts / "Arial Bold Italic.ttf")))
    from reportlab.pdfbase.pdfmetrics import registerFontFamily
    registerFontFamily("Arial", normal="Arial", bold="Arial-Bold", italic="Arial-Italic", boldItalic="Arial-BoldItalic")

    def style(size, bold=False, before=0, after=3, indent=0):
        return ParagraphStyle("s", fontName="Arial-Bold" if bold else "Arial", fontSize=size, leading=size * 1.15 * LINE,
                              spaceBefore=before, spaceAfter=after, leftIndent=indent, alignment=TA_LEFT)

    def markup(text, size=BODY_PT):
        out = []
        for kind, t, url in inline_tokens(text):
            t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            out.append({"plain": t, "bold": f"<b>{t}</b>", "italic": f"<i>{t}</i>",
                        "code": f'<font name="Courier" size="{size - 1}">{t}</font>',
                        "link": f'<link href="{url}" color="#1155CC"><u>{t}</u></link>'}[kind])
        return "".join(out)

    story = []
    for block in blocks:
        kind = block[0]
        if kind == "title":
            story.append(Paragraph(markup(block[1]), style(TITLE_PT, True, after=6)))
        elif kind == "h":
            s = style(H1_PT, True, before=7, after=3); s.textColor = colors.HexColor("#1F3A5F")
            story.append(Paragraph(markup(block[1]), s))
        elif kind == "p":
            story.append(Paragraph(markup(block[1]), style(BODY_PT)))
        elif kind == "li":
            _, level, ordered, text = block
            bullet = "•"
            story.append(Paragraph(markup(text), style(BODY_PT, after=1, indent=14 + 14 * level),
                                   bulletText=bullet))
        elif kind == "code":
            story.append(Preformatted(block[1], ParagraphStyle("c", fontName="Courier", fontSize=CODE_PT,
                                                               leading=CODE_PT * 1.2, backColor=colors.HexColor("#F3F4F6"))))
            story.append(Spacer(1, 4))
        elif kind == "table":
            rows = block[1]
            width = A4[0] - 2 * MARGIN_CM * cm
            data = [[Paragraph(markup(c, SMALL_PT), style(SMALL_PT, bold=r == 0, after=0)) for c in row] for r, row in enumerate(rows)]
            lens = [max(len(re.sub(r"[*`]", "", row[c])) for row in rows) for c in range(len(rows[0]))]
            ws = [max(0.16, min(0.6, l / sum(lens))) for l in lens]
            ws = [w / sum(ws) * width for w in ws]
            t = Table(data, colWidths=ws, repeatRows=1)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9CA3AF")),
                                   ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF6")),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
            story.extend([t, Spacer(1, 5)])
    doc = SimpleDocTemplate(str(OUT_PDF), pagesize=A4, leftMargin=MARGIN_CM * cm, rightMargin=MARGIN_CM * cm,
                            topMargin=MARGIN_CM * cm, bottomMargin=MARGIN_CM * cm,
                            title="RepoLens: Building and Improving an Observable GitHub Intelligence Agent")
    doc.build(story)
    from pypdf import PdfReader
    return len(PdfReader(str(OUT_PDF)).pages)


if __name__ == "__main__":
    blocks = parse(SRC.read_text())
    build_docx(blocks)
    pages = build_pdf(blocks)
    words = len(re.findall(r"\w+", SRC.read_text()))
    print(f"{OUT_DOCX.name} written; {OUT_PDF.name}: {pages} A4 pages; source words: {words}")
    sys.exit(0 if pages <= 4 else 1)
