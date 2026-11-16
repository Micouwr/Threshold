# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.

"""Resume formatter: parse structured AI resume output and render styled PDF/DOCX.

The tailoring prompts instruct the model to output a strict structure:
  ALL CAPS name line, tagline, contact line, ## section headers,
  ### Role | Company job headers, *location | dates* meta lines,
  - bullet points, and **bold** labels.

This module parses that structure and renders it with professional
formatting (centered header, styled sections, proper bullets) instead
of the raw text dump the old export produced.

A style record (font, per-element sizes, name alignment, spacing)
controls the look. Words and look stay apart: the parsed blocks are
the source of truth, and the style only changes how they render. The
default style matches Ryan's resume, measured from the document.
"""

import logging
import os
import re
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

# Default style, measured from Ryan's resume in the Google Doc, verified
# live 2026-11-15. Sizes in points.
DEFAULT_STYLE = {
    "font": "Calibri",
    "sizes": {
        "name": 22,
        "tagline": 11,
        "contact": 9.5,
        "section": 12.5,
        "job": 11,
        "job_meta": 10,
        "body": 10.5,
    },
    "name_align": "center",
    "spacing": "standard",
}

STYLE_FONTS = ("Calibri", "Arial", "Georgia")

# Size control ranges in points, in 0.5 point steps. Each element is
# independently adjustable from its measured starting value.
SIZE_RANGES = {
    "name": (14, 24),
    "tagline": (9, 13),
    "contact": (8, 11),
    "section": (10, 14),
    "job": (9, 13),
    "job_meta": (8, 11),
    "body": (9, 12),
}
SIZE_STEP = 0.5


def resolve_style(style):
    """Fill a style record with defaults, key by key.

    Accepts None, an empty dict, or a partial record. Missing keys fall
    back to the default, including each size individually. Unknown
    values fall back to the default for that key and log a warning.
    The returned record is a fresh dict; the default constant is never
    mutated. Never fails.
    """
    resolved = {
        "font": DEFAULT_STYLE["font"],
        "sizes": dict(DEFAULT_STYLE["sizes"]),
        "name_align": DEFAULT_STYLE["name_align"],
        "spacing": DEFAULT_STYLE["spacing"],
    }
    if not style:
        return resolved
    if not isinstance(style, dict):
        logger.warning("Style record is not a dict, using defaults")
        return resolved
    font = style.get("font")
    if font in STYLE_FONTS:
        resolved["font"] = font
    elif font is not None:
        logger.warning("Unknown style font %r, using default", font)
    sizes = style.get("sizes")
    if isinstance(sizes, dict):
        for key, default in DEFAULT_STYLE["sizes"].items():
            value = sizes.get(key)
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                logger.warning("Style size for %s is not a number, using default", key)
                continue
            if number < 6 or number > 36:
                logger.warning("Style size for %s out of range, using default", key)
                continue
            resolved["sizes"][key] = number
    elif sizes is not None:
        logger.warning("Style sizes are not a dict, using defaults")
    align = style.get("name_align")
    if align in ("center", "left"):
        resolved["name_align"] = align
    elif align is not None:
        logger.warning("Unknown name alignment %r, using default", align)
    spacing = style.get("spacing")
    if spacing in ("standard", "compact"):
        resolved["spacing"] = spacing
    elif spacing is not None:
        logger.warning("Unknown spacing %r, using default", spacing)
    return resolved


# Space before and after each element, in points, at standard spacing.
# These are the values the fixed house style used.
_STANDARD_SPACING = {
    "name": (0, 4),
    "tagline": (0, 2),
    "contact": (0, 10),
    "section": (12, 4),
    "job": (8, 2),
    "job_meta": (0, 4),
    "bullet": (0, 3),
    "paragraph": (0, 6),
    "rule": (0, 6),
}


def style_spacing(spacing_mode):
    """Space before and after each element, in points. Compact halves
    the standard values, with a minimum of 1 point; zero stays zero."""
    if spacing_mode == "compact":
        return {
            key: (max(1, before / 2) if before else 0,
                  max(1, after / 2) if after else 0)
            for key, (before, after) in _STANDARD_SPACING.items()
        }
    return dict(_STANDARD_SPACING)


def _leading(element, size):
    """Line height for an element: headers add 3, contact adds 2,
    body text adds 4, matching the old fixed proportions."""
    if element == "contact":
        return size + 2
    if element in ("bullet", "paragraph"):
        return size + 4
    return size + 3


# ---------------------------------------------------------------------------
# Parser: structured text -> list of blocks
# ---------------------------------------------------------------------------

def parse_structured_resume(text):
    """Parse structured resume text into a list of content blocks.

    Each block is a dict: {"type": ..., "text": ...}
    Types: name, tagline, contact, section, job, job_meta, bullet, paragraph
    """
    lines = [ln.rstrip() for ln in text.split("\n")]
    # Drop leading/trailing blank lines; blank lines inside are skipped in the loop below
    stripped = [ln for ln in lines]
    while stripped and not stripped[0].strip():
        stripped.pop(0)
    while stripped and not stripped[-1].strip():
        stripped.pop()

    blocks = []
    header_lines_seen = 0  # first 3 non-empty lines: name, tagline, contact

    for line in stripped:
        s = line.strip()
        if not s:
            continue

        # Section header: ## TEXT
        if s.startswith("## "):
            blocks.append({"type": "section", "text": s[3:].strip()})
            continue
        # Job header: ### Role | Company
        if s.startswith("### "):
            blocks.append({"type": "job", "text": s[4:].strip()})
            continue
        # Bullet: - text  (also handle * bullets that are not *italic* lines)
        if s.startswith("- ") or s.startswith("\u2022 "):
            blocks.append({"type": "bullet", "text": s[2:].strip()})
            continue
        # Italic meta line: *location | dates*
        if s.startswith("*") and s.endswith("*") and len(s) > 2:
            blocks.append({"type": "job_meta", "text": s[1:-1].strip()})
            continue

        # Header block: first three content lines are name / tagline / contact
        if header_lines_seen < 3 and not any(
            b["type"] in ("section", "job", "job_meta", "bullet") for b in blocks
        ):
            if header_lines_seen == 0:
                blocks.append({"type": "name", "text": s})
            elif header_lines_seen == 1:
                blocks.append({"type": "tagline", "text": s})
            else:
                blocks.append({"type": "contact", "text": s})
            header_lines_seen += 1
            continue

        blocks.append({"type": "paragraph", "text": s})

    return blocks


def _md_bold_to_html(text):
    """Convert **bold** markers to reportlab <b> tags; escape HTML specials."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)


def split_bold_runs(text):
    """Split text into (segment, bold) tuples on ** markers."""
    parts = re.split(r"(\*\*.+?\*\*)", text)
    runs = []
    for p in parts:
        if p.startswith("**") and p.endswith("**"):
            runs.append((p[2:-2], True))
        elif p:
            runs.append((p, False))
    return runs


# ---------------------------------------------------------------------------
# PDF fonts: register the style font, fall back to Helvetica
# ---------------------------------------------------------------------------

# Windows font file names for each listed font: regular, bold, italic,
# bold italic. All three fonts ship with Windows.
_FONT_FILES = {
    "Calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
    "Arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    "Georgia": ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
}

_PDF_FONT_CACHE = {}


def _resolve_pdf_fonts(font_name):
    """ReportLab font names for a style font: (regular, bold, italic).

    Registers the TrueType files from the Windows fonts folder when
    present. Falls back to Helvetica when the files are missing, and
    logs a warning once per font. A missing bold or italic face maps
    to the regular face. Never raises for a missing font.
    """
    if font_name in _PDF_FONT_CACHE:
        return _PDF_FONT_CACHE[font_name]
    fallback = ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique")
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError:
        _PDF_FONT_CACHE[font_name] = fallback
        return fallback
    files = _FONT_FILES.get(font_name)
    if files is None:
        _PDF_FONT_CACHE[font_name] = fallback
        return fallback
    fonts_dir = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    regular_file, bold_file, italic_file, bold_italic_file = files
    if not (fonts_dir / regular_file).exists():
        logger.warning("Font file for %s not found, PDF falls back to Helvetica", font_name)
        _PDF_FONT_CACHE[font_name] = fallback
        return fallback
    names = {"regular": font_name, "bold": font_name,
             "italic": font_name, "bold_italic": font_name}
    try:
        pdfmetrics.registerFont(TTFont(font_name, str(fonts_dir / regular_file)))
        for key, filename, suffix in (("bold", bold_file, "-Bold"),
                                      ("italic", italic_file, "-Italic"),
                                      ("bold_italic", bold_italic_file, "-BoldItalic")):
            path = fonts_dir / filename
            if path.exists():
                name = font_name + suffix
                pdfmetrics.registerFont(TTFont(name, str(path)))
                names[key] = name
        pdfmetrics.registerFontFamily(font_name, normal=names["regular"],
                                      bold=names["bold"], italic=names["italic"],
                                      boldItalic=names["bold_italic"])
    except Exception as exc:
        logger.warning("Could not register font %s (%s), PDF falls back to Helvetica",
                       font_name, exc)
        _PDF_FONT_CACHE[font_name] = fallback
        return fallback
    resolved = (names["regular"], names["bold"], names["italic"])
    _PDF_FONT_CACHE[font_name] = resolved
    return resolved


def _pdf_styles(style, fonts):
    """ReportLab paragraph styles for a resolved style record."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.colors import HexColor

    regular, bold, italic = fonts
    sizes = style["sizes"]
    spacing = style_spacing(style["spacing"])
    header_align = TA_CENTER if style["name_align"] == "center" else TA_LEFT
    gray = HexColor("#555555")

    def make(name, element, font_name, size_key, align, color=None, **extra):
        before, after = spacing[element]
        kwargs = {"fontSize": sizes[size_key],
                  "leading": _leading(element, sizes[size_key]),
                  "alignment": align, "fontName": font_name,
                  "spaceBefore": before, "spaceAfter": after}
        if color is not None:
            kwargs["textColor"] = color
        kwargs.update(extra)
        return ParagraphStyle(name, **kwargs)

    return {
        "name": make("Name", "name", bold, "name", header_align),
        "tagline": make("Tagline", "tagline", bold, "tagline", header_align),
        "contact": make("Contact", "contact", regular, "contact", header_align, color=gray),
        "section": make("Section", "section", bold, "section", TA_LEFT),
        "job": make("Job", "job", bold, "job", TA_LEFT),
        "job_meta": make("JobMeta", "job_meta", italic, "job_meta", TA_LEFT, color=gray),
        "bullet": make("Bullet", "bullet", regular, "body", TA_LEFT,
                       leftIndent=18, bulletIndent=8),
        "paragraph": make("Para", "paragraph", regular, "body", TA_LEFT),
        "footer": ParagraphStyle("Footer", fontSize=8, leading=10,
                                 alignment=TA_CENTER, textColor=gray),
    }


# ---------------------------------------------------------------------------
# PDF renderer (reportlab)
# ---------------------------------------------------------------------------

def render_pdf(blocks, output_path, candidate_name="", cover_letter_text="", style=None):
    """Render blocks to a styled PDF. Returns the page count."""
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, HRFlowable, PageBreak,
    )
    from reportlab.lib.units import inch
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.colors import HexColor

    resolved = resolve_style(style)
    fonts = _resolve_pdf_fonts(resolved["font"])
    styles = _pdf_styles(resolved, fonts)
    rule_after = style_spacing(resolved["spacing"])["rule"][1]
    gray = HexColor("#555555")
    rule_color = HexColor("#999999")

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(fonts[0], 8)
        canvas.setFillColor(gray)
        label = f"{candidate_name} | {doc.page}" if candidate_name else str(doc.page)
        canvas.drawCentredString(letter[0] / 2, 0.5 * inch, label)
        canvas.restoreState()

    doc = SimpleDocTemplate(
        str(output_path), pagesize=letter,
        leftMargin=0.7 * inch, rightMargin=0.7 * inch,
        topMargin=0.6 * inch, bottomMargin=0.7 * inch,
        title=f"Resume - {candidate_name}" if candidate_name else "Resume",
    )

    story = []
    for b in blocks:
        t = b["type"]
        html = _md_bold_to_html(b["text"])
        if t == "name":
            story.append(Paragraph(html, styles["name"]))
        elif t == "tagline":
            story.append(Paragraph(html, styles["tagline"]))
        elif t == "contact":
            story.append(Paragraph(html, styles["contact"]))
        elif t == "section":
            story.append(Paragraph(html, styles["section"]))
            story.append(HRFlowable(width="100%", thickness=0.5,
                                    color=rule_color, spaceAfter=rule_after))
        elif t == "job":
            story.append(Paragraph(html, styles["job"]))
        elif t == "job_meta":
            story.append(Paragraph(html, styles["job_meta"]))
        elif t == "bullet":
            story.append(Paragraph(html, styles["bullet"], bulletText="\u2022"))
        else:
            story.append(Paragraph(html, styles["paragraph"]))

    # Cover letter on its own section after the resume. No page break
    # when there are no resume blocks, so a cover-only render counts
    # the letter alone instead of a blank first page.
    if cover_letter_text and cover_letter_text.strip():
        if story:
            story.append(PageBreak())
        story.append(Paragraph("Cover Letter", styles["section"]))
        story.append(HRFlowable(width="100%", thickness=0.5,
                                color=rule_color, spaceAfter=rule_after))
        for para in cover_letter_text.strip().split("\n"):
            if para.strip():
                story.append(Paragraph(_md_bold_to_html(para.strip()),
                                       styles["paragraph"]))

    page_count = [0]

    def count_pages(canvas, doc):
        page_count[0] = max(page_count[0], doc.page)
        footer(canvas, doc)

    doc.build(story, onFirstPage=count_pages, onLaterPages=count_pages)
    return page_count[0]


# ---------------------------------------------------------------------------
# DOCX renderer (python-docx)
# ---------------------------------------------------------------------------

def render_docx(blocks, output_path, candidate_name="", cover_letter_text="", style=None):
    """Render blocks to a styled Word document."""
    from docx import Document
    from docx.shared import Pt, Inches, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    resolved = resolve_style(style)
    sizes = resolved["sizes"]
    spacing = style_spacing(resolved["spacing"])
    font_name = resolved["font"]
    header_centered = resolved["name_align"] == "center"

    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.7)
        section.left_margin = Inches(0.7)
        section.right_margin = Inches(0.7)

    # Footer: NAME | page number
    footer_para = doc.sections[0].footer.paragraphs[0]
    footer_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if candidate_name:
        run = footer_para.add_run(f"{candidate_name} | ")
        run.font.name = font_name
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    # PAGE field
    fld_char1 = OxmlElement("w:fldChar")
    fld_char1.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    fld_char2 = OxmlElement("w:fldChar")
    fld_char2.set(qn("w:fldCharType"), "end")
    run = footer_para.add_run()
    run.font.name = font_name
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    run._r.append(fld_char1)
    run._r.append(instr)
    run._r.append(fld_char2)

    def add_styled(text, size, bold=False, italic=False, centered=False,
                   space_after=6, space_before=0, color=None):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(space_after)
        p.paragraph_format.space_before = Pt(space_before)
        if centered:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for segment, seg_bold in split_bold_runs(text):
            run = p.add_run(segment)
            run.font.name = font_name
            run.font.size = Pt(size)
            run.bold = bold or seg_bold
            run.italic = italic
            if color:
                run.font.color.rgb = color
        return p

    def add_section_header(text):
        before, after = spacing["section"]
        p = add_styled(text, sizes["section"], bold=True,
                       space_before=before, space_after=after)
        # Bottom border under section header
        pPr = p._p.get_or_add_pPr()
        pBdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "6")
        bottom.set(qn("w:color"), "999999")
        pBdr.append(bottom)
        pPr.append(pBdr)
        return p

    gray = RGBColor(0x55, 0x55, 0x55)

    for b in blocks:
        t = b["type"]
        txt = b["text"]
        if t == "name":
            add_styled(txt.upper(), sizes["name"], bold=True, centered=header_centered,
                       space_after=spacing["name"][1])
        elif t == "tagline":
            add_styled(txt, sizes["tagline"], bold=True, centered=header_centered,
                       space_after=spacing["tagline"][1])
        elif t == "contact":
            add_styled(txt, sizes["contact"], centered=header_centered,
                       space_after=spacing["contact"][1], color=gray)
        elif t == "section":
            add_section_header(txt)
        elif t == "job":
            add_styled(txt, sizes["job"], bold=True,
                       space_before=spacing["job"][0], space_after=spacing["job"][1])
        elif t == "job_meta":
            add_styled(txt, sizes["job_meta"], italic=True,
                       space_after=spacing["job_meta"][1], color=gray)
        elif t == "bullet":
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(spacing["bullet"][1])
            for segment, seg_bold in split_bold_runs(txt):
                run = p.add_run(segment)
                run.font.name = font_name
                run.font.size = Pt(sizes["body"])
                run.bold = seg_bold
        else:
            add_styled(txt, sizes["body"], space_after=spacing["paragraph"][1])

    # Cover letter after the resume
    if cover_letter_text and cover_letter_text.strip():
        doc.add_page_break()
        add_section_header("Cover Letter")
        for para in cover_letter_text.strip().split("\n"):
            if para.strip():
                add_styled(para.strip(), sizes["body"],
                           space_after=spacing["paragraph"][1])

    doc.save(str(output_path))


# ---------------------------------------------------------------------------
# Page counts: resume and cover counted separately, never totaled
# ---------------------------------------------------------------------------

def _render_pdf_to_temp(render):
    """Run a render function against a throwaway temp file and return
    its page count. The temp file is always deleted."""
    handle, tmp_path = tempfile.mkstemp(suffix=".pdf")
    os.close(handle)
    try:
        return render(tmp_path)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def count_resume_pages(blocks, style=None):
    """Page count of the resume blocks alone, with no cover text."""
    if not blocks:
        return 0
    return _render_pdf_to_temp(lambda path: render_pdf(blocks, path, style=style))


def count_cover_pages(cover_letter_text, style=None):
    """Page count of the cover letter alone, with no resume blocks."""
    if not cover_letter_text or not cover_letter_text.strip():
        return 0
    return _render_pdf_to_temp(
        lambda path: render_pdf([], path, cover_letter_text=cover_letter_text,
                                style=style))


def separate_page_counts(resume_text, cover_letter_text, style=None):
    """Resume and cover page counts, counted separately, never totaled.
    Returns (resume_pages, cover_pages)."""
    blocks = parse_structured_resume(resume_text)
    return count_resume_pages(blocks, style), count_cover_pages(cover_letter_text, style)


# ---------------------------------------------------------------------------
# Convenience: format the resume portion of tailor output
# ---------------------------------------------------------------------------

def extract_resume_text(tailored_output):
    """Pull the resume text from between the [TAILORING_COMPLETE] and
    [COVER LETTER] delimiters."""
    start = tailored_output.find("[TAILORING_COMPLETE]")
    end = tailored_output.find("[COVER LETTER]")
    if start == -1:
        return tailored_output.strip()
    start += len("[TAILORING_COMPLETE]")
    resume = tailored_output[start:end if end != -1 else len(tailored_output)]
    return resume.strip()


def format_resume_file(input_path, output_path, fmt="pdf", cover_letter_path=None, style=None):
    """Read a saved tailored resume text file and write a styled PDF or DOCX.

    Returns (output_path, pdf_page_count or None). The page count is
    the total for the combined file; use separate_page_counts for the
    resume and cover counts apart.
    """
    text = Path(input_path).read_text(encoding="utf-8")
    resume_text = extract_resume_text(text)
    blocks = parse_structured_resume(resume_text)
    name = next((b["text"] for b in blocks if b["type"] == "name"), "")
    cover_letter_text = ""
    if cover_letter_path and Path(cover_letter_path).exists():
        cover_letter_text = Path(cover_letter_path).read_text(encoding="utf-8")
    fmt = fmt.lower().lstrip(".")
    if fmt == "pdf":
        pages = render_pdf(blocks, output_path, candidate_name=name,
                           cover_letter_text=cover_letter_text, style=style)
        return str(output_path), pages
    elif fmt in ("docx", "word"):
        render_docx(blocks, output_path, candidate_name=name,
                    cover_letter_text=cover_letter_text, style=style)
        return str(output_path), None
    raise ValueError(f"Unsupported format: {fmt}")
