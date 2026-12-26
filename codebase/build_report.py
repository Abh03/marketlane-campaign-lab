"""Build the editable Word report from the current Markdown draft."""

from pathlib import Path
import re

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


def add_inline(paragraph, text):
    for bit in re.split(r"(\*\*.+?\*\*|`[^`]+`)", text):
        if bit.startswith("**") and bit.endswith("**"):
            paragraph.add_run(bit[2:-2]).bold = True
        elif bit.startswith("`") and bit.endswith("`"):
            paragraph.add_run(bit[1:-1]).italic = True
        elif bit:
            paragraph.add_run(bit)


def init_document():
    doc = Document()
    for section in doc.sections:
        section.page_width, section.page_height = Inches(8.5), Inches(11)
        section.top_margin = section.bottom_margin = section.left_margin = section.right_margin = Inches(1)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Times New Roman", Pt(12)
    normal.paragraph_format.line_spacing = 1.1
    normal.paragraph_format.space_after = Pt(6)
    for name, size in (("Title", 19), ("Heading 1", 15), ("Heading 2", 13)):
        style = doc.styles[name]
        style.font.name, style.font.size = "Times New Roman", Pt(size)
        style.font.color.rgb = RGBColor.from_string("000000")
        style.paragraph_format.keep_with_next = True
        style.paragraph_format.space_after = Pt(6)
        border = style.element.xpath("./w:pPr/w:pBdr")
        if border:
            border[0].getparent().remove(border[0])
    table_body = doc.styles.add_style("Report table text", WD_STYLE_TYPE.PARAGRAPH)
    table_body.base_style = normal
    table_body.font.size = Pt(11)
    table_body.paragraph_format.space_after = Pt(4)
    table_body.paragraph_format.space_before = Pt(4)
    footer = doc.sections[0].footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run("MarketLane Campaign Lab · Draft · ")
    page = OxmlElement("w:fldSimple")
    page.set(qn("w:instr"), "PAGE")
    footer._p.append(page)
    return doc


def add_table(doc, rows):
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    table.style = "Table Grid"
    header = OxmlElement("w:tblHeader")
    table.rows[0]._tr.get_or_add_trPr().append(header)
    for index, (row, values) in enumerate(zip(table.rows, rows, strict=True)):
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for cell, text in zip(row.cells, values, strict=True):
            paragraph = cell.paragraphs[0]
            paragraph.style = "Report table text"
            add_inline(paragraph, text)
            if index == 0:
                paragraph.paragraph_format.keep_with_next = True
                for run in paragraph.runs:
                    run.bold = True
            elif re.fullmatch(r"[+−-]?[\d,.%]+(?: pp)?", text):
                paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT


def main():
    root = Path(__file__).resolve().parents[1]
    source = (root / "approach_and_results.md").read_text(encoding="utf-8")
    doc = init_document()
    doc.core_properties.title = "MarketLane Campaign Lab"
    doc.core_properties.subject = "Editable capstone report draft"
    for block in source.strip().split("\n\n"):
        lines = block.splitlines()
        if block.startswith("## "):
            doc.add_heading(block[3:], level=1)
        elif block.startswith("# "):
            doc.add_paragraph(block[2:], style="Title")
        elif block.startswith("|"):
            rows = [[cell.strip() for cell in row.strip().strip("|").split("|")]
                    for row in lines if not re.fullmatch(r"[| :\-]+", row)]
            add_table(doc, rows)
        else:
            add_inline(doc.add_paragraph(), " ".join(line.strip() for line in lines))
    doc.save(root / "approach_and_results.docx")


if __name__ == "__main__":
    main()
