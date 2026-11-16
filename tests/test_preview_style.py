#!/usr/bin/env python3
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.

"""Formatted preview and style tests. Offline, no live API calls, fixed
strings only.

The GUI module is imported but never instantiated: flag matching and
export behavior run on unbuilt instances with stubbed dialogs, so
these tests need no display.
"""

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "gui"))

import tkinter_app
from resume_formatter import (
    DEFAULT_STYLE,
    STYLE_FONTS,
    _pdf_styles,
    _resolve_pdf_fonts,
    count_cover_pages,
    count_resume_pages,
    parse_structured_resume,
    render_docx,
    render_pdf,
    resolve_style,
    separate_page_counts,
    style_spacing,
)
import resume_formatter as formatter_mod

SHORT_RESUME = """JOHN SMITH
Technical Operations Leader
Louisville, KY | john@example.com

## PROFESSIONAL SUMMARY
Twenty years leading technical operations.

## PROFESSIONAL EXPERIENCE
### Technical Operations Leader | CIMSystem
*Louisville, KY | 2018 to 2025*
- Built a Document360 knowledge base.
- Created a dealer training program.
"""

SHORT_COVER = "Dear hiring team,\n\nI am applying for this role.\n\nWilliam Ryan"

JOB_TEXT = "Senior Manager, Technical Operations\nJob description body."

MEASURED_SIZES = {
    "name": 22,
    "tagline": 11,
    "contact": 9.5,
    "section": 12.5,
    "job": 11,
    "job_meta": 10,
    "body": 10.5,
}


def test_default_style_constant_matches_ryans_resume():
    assert DEFAULT_STYLE["font"] == "Calibri"
    assert DEFAULT_STYLE["sizes"]["body"] == 10.5
    assert DEFAULT_STYLE["name_align"] == "center"
    assert DEFAULT_STYLE["spacing"] == "standard"


def test_default_sizes_match_measured_table_and_reset_restores_them():
    assert DEFAULT_STYLE["sizes"] == MEASURED_SIZES
    changed = resolve_style({"sizes": {"name": 18}})
    assert changed["sizes"]["name"] == 18
    for key, value in MEASURED_SIZES.items():
        if key != "name":
            assert changed["sizes"][key] == value
    reset = resolve_style(None)
    assert reset["sizes"] == MEASURED_SIZES
    working = resolve_style(None)
    working["sizes"]["name"] = 18
    assert DEFAULT_STYLE["sizes"]["name"] == 22


def test_style_with_missing_keys_falls_back_key_by_key():
    assert resolve_style(None) == DEFAULT_STYLE
    assert resolve_style({}) == DEFAULT_STYLE
    assert resolve_style({"font": "Arial"})["sizes"] == MEASURED_SIZES
    assert resolve_style({"font": "Arial"})["name_align"] == "center"
    assert resolve_style({"font": "Arial"})["spacing"] == "standard"
    partial = resolve_style({"sizes": {"body": 11}})
    assert partial["sizes"]["body"] == 11
    assert partial["sizes"]["name"] == 22
    assert partial["font"] == "Calibri"
    none_size = resolve_style({"sizes": {"name": None, "body": 12}})
    assert none_size["sizes"]["name"] == 22
    assert none_size["sizes"]["body"] == 12


def test_unknown_font_falls_back_and_missing_font_file_uses_helvetica(tmp_path, monkeypatch):
    assert resolve_style({"font": "Papyrus"})["font"] == "Calibri"
    saved_cache = dict(formatter_mod._PDF_FONT_CACHE)
    formatter_mod._PDF_FONT_CACHE.clear()
    try:
        monkeypatch.setenv("SystemRoot", str(tmp_path / "NoWindows"))
        assert _resolve_pdf_fonts("Calibri")[0] == "Helvetica"
        blocks = parse_structured_resume(SHORT_RESUME)
        pages = render_pdf(blocks, tmp_path / "fallback.pdf", style={"font": "Calibri"})
        assert pages >= 1
        assert (tmp_path / "fallback.pdf").exists()
    finally:
        formatter_mod._PDF_FONT_CACHE.clear()
        formatter_mod._PDF_FONT_CACHE.update(saved_cache)


def test_pdf_render_completes_with_each_listed_font(tmp_path):
    blocks = parse_structured_resume(SHORT_RESUME)
    for font in STYLE_FONTS:
        out = tmp_path / f"{font}.pdf"
        pages = render_pdf(blocks, out, candidate_name="JOHN SMITH",
                           cover_letter_text=SHORT_COVER, style={"font": font})
        assert pages >= 1
        assert out.exists()


def test_separate_counts_and_combined_count_equals_their_sum(tmp_path):
    blocks = parse_structured_resume(SHORT_RESUME)
    assert count_resume_pages(blocks) == 1
    assert count_cover_pages(SHORT_COVER) == 1
    assert separate_page_counts(SHORT_RESUME, SHORT_COVER) == (1, 1)
    combined = render_pdf(blocks, tmp_path / "combined.pdf",
                          candidate_name="JOHN SMITH", cover_letter_text=SHORT_COVER)
    assert combined == 2
    assert count_resume_pages([]) == 0
    assert count_cover_pages("") == 0
    assert count_cover_pages("   ") == 0


def test_parser_fallback_is_unchanged_and_drops_no_text():
    text = (
        "JOHN SMITH\nTagline here\ncontact line\n## \n- \n###\n*unclosed\n"
        "random line with **bold** and stuff\n"
    )
    blocks = parse_structured_resume(text)
    joined = " ".join(block["text"] for block in blocks)
    for token in ("JOHN SMITH", "Tagline here", "contact line",
                  "##", "-", "###", "*unclosed", "random line", "bold"):
        assert token in joined
    malformed = [b for b in blocks if b["text"] in ("##", "-", "###", "*unclosed")]
    assert len(malformed) == 4
    assert all(b["type"] == "paragraph" for b in malformed)


class _FakeBox:
    """A stand-in for a preview textbox: holds rendered text and records tags."""

    def __init__(self, text):
        self.text = text
        self.tags = []

    def configure(self, **kwargs):
        pass

    def tag_config(self, *args, **kwargs):
        pass

    def get(self, *args):
        return self.text

    def tag_add(self, tag, start, end):
        self.tags.append((tag, start, end))


def test_flag_line_matching_strips_markers_and_unmatched_flag_is_safe():
    strip = tkinter_app.strip_preview_markers
    assert strip("### Role | Company") == "Role | Company"
    assert strip("## PROFESSIONAL SUMMARY") == "PROFESSIONAL SUMMARY"
    assert strip("- **AI Governance:** built the thing") == "AI Governance: built the thing"
    assert strip("*Louisville, KY | 2018 to 2025*") == "Louisville, KY | 2018 to 2025"
    assert strip("- plain bullet") == "plain bullet"

    app = tkinter_app.JobAppTkinter.__new__(tkinter_app.JobAppTkinter)
    app._log_message = lambda *args, **kwargs: None
    app._logged_highlight_misses = set()

    rendered = "WILLIAM RYAN MICOU\nRole | Company\nBuilt the thing.\n"
    box = _FakeBox(rendered)
    app._highlight_flags(box, [{"kind": "employer", "value": "Company",
                                "where": "resume", "line": "### Role | Company",
                                "source_note": ""}])
    assert ("flag", "2.0", "2.end") in box.tags

    box = _FakeBox(rendered)
    app._highlight_flags(box, [{"kind": "employer", "value": "No Such Company",
                                "where": "resume", "line": "### No Such Job",
                                "source_note": ""}])
    assert box.tags == []


def test_style_record_round_trip_and_null_reads_as_default(tmp_path, monkeypatch):
    import database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "database" / "applications.db")
    manager = database.DatabaseManager()
    style = {"font": "Georgia", "sizes": dict(MEASURED_SIZES, name=18),
             "name_align": "left", "spacing": "compact"}
    manager.add_application(
        job_title="Manager", company_name="Acme", job_url="",
        resume_path="r.txt", cover_letter_path="c.txt",
        job_description_path="j.txt", style_json=json.dumps(style))
    manager.add_application(
        job_title="Other", company_name="Globex", job_url="",
        resume_path="r2.txt", cover_letter_path="c2.txt")
    records = {row["job_title"]: row for row in manager.get_all_applications()}
    assert json.loads(records["Manager"]["style_json"]) == style
    assert resolve_style(json.loads(records["Manager"]["style_json"])) == resolve_style(style)
    assert records["Other"]["style_json"] is None
    assert resolve_style(records["Other"]["style_json"]) == resolve_style(None)

    app = tkinter_app.JobAppTkinter.__new__(tkinter_app.JobAppTkinter)
    app.db_manager = manager
    app._log_message = lambda *args, **kwargs: None
    monkeypatch.setattr(tkinter_app, "APPLICATIONS_PATH", tmp_path / "Applied")
    monkeypatch.setattr(tkinter_app.messagebox, "showinfo", lambda *a, **k: None)
    app.save_outputs(SHORT_RESUME, SHORT_COVER, "Manager", "Acme", JOB_TEXT,
                     style={"font": "Arial"})
    saved = [row for row in manager.get_all_applications()
             if row["job_title"] == "Manager" and row["style_json"]]
    assert len(saved) == 2
    assert json.loads(saved[0]["style_json"])["font"] in ("Georgia", "Arial")
    assert json.loads(saved[1]["style_json"])["font"] in ("Georgia", "Arial")


def test_migration_adds_style_column_with_existing_rows_intact(tmp_path, monkeypatch):
    import sqlite3

    import database

    db_path = tmp_path / "database" / "applications.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_title TEXT NOT NULL,
            company_name TEXT NOT NULL,
            job_url TEXT,
            resume_path TEXT,
            cover_letter_path TEXT,
            job_description_path TEXT,
            match_score INTEGER DEFAULT 0,
            match_summary TEXT,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("INSERT INTO applications (job_title, company_name) VALUES ('Manager', 'Acme')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(database, "DB_PATH", db_path)
    manager = database.DatabaseManager()
    rows = manager.get_all_applications()
    assert len(rows) == 1
    assert rows[0]["job_title"] == "Manager"
    assert rows[0]["style_json"] is None
    manager.add_application(job_title="Other", company_name="Globex", job_url="",
                            resume_path="r.txt", cover_letter_path="c.txt",
                            style_json='{"font": "Arial"}')
    assert len(manager.get_all_applications()) == 2


def test_docx_render_with_style_sets_run_fonts_and_sizes(tmp_path):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    blocks = parse_structured_resume(SHORT_RESUME)
    style = {"font": "Arial",
             "sizes": dict(MEASURED_SIZES, name=20, body=11),
             "name_align": "left", "spacing": "standard"}
    out = tmp_path / "styled.docx"
    render_docx(blocks, out, candidate_name="JOHN SMITH",
                cover_letter_text=SHORT_COVER, style=style)
    doc = Document(str(out))
    runs = [run for para in doc.paragraphs for run in para.runs if run.text]
    assert runs
    assert all(run.font.name == "Arial" for run in runs)
    name_para = next(para for para in doc.paragraphs if "JOHN SMITH" in para.text)
    assert name_para.alignment != WD_ALIGN_PARAGRAPH.CENTER
    assert name_para.runs[0].font.size.pt == 20
    bullet_para = next(para for para in doc.paragraphs if "Document360" in para.text)
    assert bullet_para.runs[0].font.size.pt == 11


def test_text_and_ats_exports_ignore_style(tmp_path, monkeypatch):
    import zipfile

    resume_file = tmp_path / "resume.txt"
    resume_file.write_text(SHORT_RESUME, encoding="utf-8")
    cover_file = tmp_path / "cover.txt"
    cover_file.write_text(SHORT_COVER, encoding="utf-8")
    jd_file = tmp_path / "jd.txt"
    jd_file.write_text(JOB_TEXT, encoding="utf-8")
    styled = json.dumps({"font": "Georgia", "sizes": dict(MEASURED_SIZES, name=18),
                         "name_align": "left", "spacing": "compact"})

    def make_app(style_json):
        app = tkinter_app.JobAppTkinter.__new__(tkinter_app.JobAppTkinter)
        app._log_message = lambda *args, **kwargs: None
        app.current_selected_app = {
            "job_title": "Manager", "company_name": "Acme",
            "resume_path": str(resume_file), "cover_letter_path": str(cover_file),
            "job_description_path": str(jd_file), "match_score": 95,
            "style_json": style_json,
        }
        return app

    monkeypatch.setattr(tkinter_app.messagebox, "showinfo", lambda *a, **k: None)
    target = {"path": None}
    monkeypatch.setattr(tkinter_app.filedialog, "asksaveasfilename",
                        lambda **kw: target["path"])

    zips = []
    for index, style_json in enumerate((styled, None)):
        target["path"] = str(tmp_path / f"out-{index}.zip")
        make_app(style_json)._export_as_text("Manager", "Acme")
        with zipfile.ZipFile(target["path"]) as zf:
            zips.append({name: zf.read(name) for name in zf.namelist()})
    assert zips[0] == zips[1]

    texts = []
    for index, style_json in enumerate((styled, None)):
        target["path"] = str(tmp_path / f"ats-{index}.txt")
        make_app(style_json)._export_as_ats_optimized("Manager", "Acme")
        text = Path(target["path"]).read_text(encoding="utf-8")
        normalized = "\n".join(line for line in text.split("\n")
                               if not line.startswith("TAILORING DATE:"))
        texts.append(normalized)
    assert texts[0] == texts[1]


def test_compact_spacing_halves_values_minimum_one_point():
    standard = style_spacing("standard")
    compact = style_spacing("compact")
    assert standard["section"] == (12, 4)
    assert compact["section"] == (6.0, 2.0)
    assert compact["tagline"] == (0, 1)
    assert compact["bullet"] == (0, 1.5)
    assert compact["contact"] == (0, 5)
    for key, (before, after) in standard.items():
        compact_before, compact_after = compact[key]
        if before:
            assert compact_before == max(1, before / 2)
        else:
            assert compact_before == 0
        if after:
            assert compact_after == max(1, after / 2)
        else:
            assert compact_after == 0


def test_left_name_alignment_renders_header_left_in_pdf_styles():
    from reportlab.lib.enums import TA_CENTER, TA_LEFT

    fonts = ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique")
    left = _pdf_styles(resolve_style({"name_align": "left"}), fonts)
    assert left["name"].alignment == TA_LEFT
    assert left["tagline"].alignment == TA_LEFT
    assert left["contact"].alignment == TA_LEFT
    assert left["section"].alignment == TA_LEFT
    centered = _pdf_styles(resolve_style(None), fonts)
    assert centered["name"].alignment == TA_CENTER
    assert centered["tagline"].alignment == TA_CENTER
    assert centered["contact"].alignment == TA_CENTER


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
