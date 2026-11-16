#!/usr/bin/env python3
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.

"""Applied folder tests. Offline, no live API calls, fixed strings only.

The GUI module is imported but never instantiated: save, delete, and
folder derivation run on unbuilt instances with stubbed dialogs, so
these tests need no display.
"""

import re
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "gui"))

import tkinter_app
from tailor import (
    FILING_COMPANY_LABEL,
    FILING_TITLE_LABEL,
    build_output_base_name,
    sanitize_path_component,
)

TIMESTAMP = "20261115_193000"
RESUME_TEXT = "WILLIAM RYAN MICOU\nTailored resume body."
COVER_TEXT = "Dear hiring manager,\nCover letter body."
JOB_TEXT = "Senior Manager, Technical Operations\nJob description body."


def _make_app(tmp_path, monkeypatch):
    """Unbuilt GUI instance wired to a throwaway database and folder."""
    import database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "database" / "applications.db")
    manager = database.DatabaseManager()
    app = tkinter_app.JobAppTkinter.__new__(tkinter_app.JobAppTkinter)
    app.db_manager = manager
    app._log_message = lambda *args, **kwargs: None
    monkeypatch.setattr(tkinter_app, "APPLICATIONS_PATH", tmp_path / "Applied")
    return app, manager


def _stub_dialogs(monkeypatch, answers=None):
    """Capture messagebox calls. askyesno answers True unless told otherwise."""
    shown = []
    monkeypatch.setattr(
        tkinter_app.messagebox, "showinfo", lambda *a, **k: shown.append(("info",) + a)
    )
    monkeypatch.setattr(
        tkinter_app.messagebox, "showwarning", lambda *a, **k: shown.append(("warn",) + a)
    )
    monkeypatch.setattr(
        tkinter_app.messagebox, "showerror", lambda *a, **k: shown.append(("error",) + a)
    )
    result = {"ask": True}
    if answers is not None:
        result.update(answers)
    monkeypatch.setattr(
        tkinter_app.messagebox, "askyesno", lambda *a, **k: result["ask"]
    )
    return shown


def _save_one(app, company="CIMSystem", title="Technical Operations Leader"):
    return app.save_outputs(RESUME_TEXT, COVER_TEXT, title, company, JOB_TEXT)


def test_save_creates_applied_folder_with_three_files(tmp_path, monkeypatch):
    app, _ = _make_app(tmp_path, monkeypatch)
    shown = _stub_dialogs(monkeypatch)
    _save_one(app)
    applied = tmp_path / "Applied"
    folders = [p for p in applied.iterdir() if p.is_dir()]
    assert len(folders) == 1
    assert re.fullmatch(
        r"CIMSystem_Technical_Operations_Leader_\d{8}_\d{6}", folders[0].name
    )
    names = sorted(p.name for p in folders[0].iterdir() if p.is_file())
    assert names == ["cover_letter.txt", "job_description.txt", "resume.txt"]
    assert len(shown) == 1
    kind, title, message = shown[0]
    assert kind == "info"
    assert title == "Files Saved Successfully"
    assert str(folders[0]) in message
    assert message.count("resume.txt") == 1
    assert message.count("cover_letter.txt") == 1
    assert message.count("job_description.txt") == 1


def test_recorded_paths_point_into_folder_and_read_back(tmp_path, monkeypatch):
    app, manager = _make_app(tmp_path, monkeypatch)
    _stub_dialogs(monkeypatch)
    _save_one(app)
    records = manager.get_all_applications()
    assert len(records) == 1
    record = records[0]
    folder = next((tmp_path / "Applied").iterdir())
    assert record["resume_path"] == str(folder / "resume.txt")
    assert record["cover_letter_path"] == str(folder / "cover_letter.txt")
    assert record["job_description_path"] == str(folder / "job_description.txt")
    assert Path(record["resume_path"]).read_text(encoding="utf-8") == RESUME_TEXT
    assert Path(record["cover_letter_path"]).read_text(encoding="utf-8") == COVER_TEXT
    assert Path(record["job_description_path"]).read_text(encoding="utf-8") == JOB_TEXT


def test_folder_name_form_with_filing_labels():
    assert build_output_base_name(
        "CIMSystem", "Technical Operations Leader", TIMESTAMP
    ) == "CIMSystem_Technical_Operations_Leader_20261115_193000"
    assert build_output_base_name(
        FILING_COMPANY_LABEL, FILING_TITLE_LABEL, TIMESTAMP
    ) == "Unknown_company_Untitled_posting_20261115_193000"


def test_sanitization_removes_illegal_characters_and_keeps_timestamp():
    name = build_output_base_name('A:B?C"D<E>F|G\\H*I', "Manager", TIMESTAMP)
    for bad in '<>:"/\\|?*':
        assert bad not in name
    assert name.endswith("_" + TIMESTAMP)
    assert build_output_base_name("Acme...", "Manager", TIMESTAMP).startswith("Acme_")
    assert build_output_base_name("Acme   ", "Manager", TIMESTAMP).startswith("Acme_")
    assert sanitize_path_component("Acme\nCorp") == "Acme_Corp"
    assert sanitize_path_component("Acme\tCorp") == "Acme_Corp"


def test_folder_name_cap_keeps_timestamp_intact():
    name = build_output_base_name("C" * 100, "T" * 100, TIMESTAMP)
    assert len(name) == 120
    assert name.endswith("_" + TIMESTAMP)
    assert name.startswith("C" * 100)


def test_legacy_record_resolves_and_derives_output_folder(tmp_path, monkeypatch):
    app, manager = _make_app(tmp_path, monkeypatch)
    legacy_dir = tmp_path / "output"
    legacy_dir.mkdir()
    resume_path = legacy_dir / "Acme_Manager_20261115_120000_resume.txt"
    resume_path.write_text(RESUME_TEXT, encoding="utf-8")
    cover_path = legacy_dir / "Acme_Manager_20261115_120000_cover_letter.txt"
    cover_path.write_text(COVER_TEXT, encoding="utf-8")
    manager.add_application(
        job_title="Manager",
        company_name="Acme",
        job_url="",
        resume_path=str(resume_path),
        cover_letter_path=str(cover_path),
        job_description_path=None,
    )
    record = manager.get_all_applications()[0]
    assert Path(record["resume_path"]).read_text(encoding="utf-8") == RESUME_TEXT
    app.current_selected_app = record
    assert app._selected_app_folder() == str(legacy_dir)


def test_export_folder_derives_from_resume_path_for_new_and_legacy(tmp_path):
    app = tkinter_app.JobAppTkinter.__new__(tkinter_app.JobAppTkinter)
    new_folder = tmp_path / "Applied" / "Acme_Manager_20261115_193000"
    app.current_selected_app = {"resume_path": str(new_folder / "resume.txt")}
    assert app._selected_app_folder() == str(new_folder)
    app.current_selected_app = {
        "resume_path": str(tmp_path / "output" / "Acme_Manager_20261115_120000_resume.txt")
    }
    assert app._selected_app_folder() == str(tmp_path / "output")


def test_condense_write_back_lands_in_folder(tmp_path, monkeypatch):
    app, manager = _make_app(tmp_path, monkeypatch)
    _stub_dialogs(monkeypatch)
    _save_one(app)
    record = manager.get_all_applications()[0]
    revised = "WILLIAM RYAN MICOU\nRevised resume body."
    with open(record["resume_path"], "w", encoding="utf-8") as handle:
        handle.write(revised)
    folder = next((tmp_path / "Applied").iterdir())
    assert Path(record["resume_path"]).parent == folder
    assert (folder / "resume.txt").read_text(encoding="utf-8") == revised


def test_delete_removes_record_and_leaves_files_on_disk(tmp_path, monkeypatch):
    app, manager = _make_app(tmp_path, monkeypatch)
    shown = _stub_dialogs(monkeypatch)
    _save_one(app)
    record = manager.get_all_applications()[0]
    folder = (tmp_path / "Applied").iterdir().__next__()
    paths = [folder / name for name in
             ("resume.txt", "cover_letter.txt", "job_description.txt")]

    class _Stub:
        def __init__(self):
            self.calls = []

        def delete(self, *args):
            self.calls.append(("delete", args))

        def configure(self, **kwargs):
            self.calls.append(("configure", kwargs))

    app.current_selected_app = record
    app.job_description_text = _Stub()
    app.tailored_resume_text = _Stub()
    app.cover_letter_text = _Stub()
    app.export_button = _Stub()
    app.delete_button = _Stub()
    app.open_folder_button = _Stub()
    app._refresh_applications_list = lambda: None
    app._delete_selected_application()

    assert manager.get_all_applications() == []
    for path in paths:
        assert path.exists()
    assert (folder / "resume.txt").read_text(encoding="utf-8") == RESUME_TEXT
    assert app.current_selected_app is None
    assert any(call[0] == "info" for call in shown)


def test_retailor_with_different_values_creates_second_folder(tmp_path, monkeypatch):
    app, manager = _make_app(tmp_path, monkeypatch)
    _stub_dialogs(monkeypatch)
    _save_one(app, company="CIMSystem", title="Technical Operations Leader")
    first = next((tmp_path / "Applied").iterdir())
    before = (first / "resume.txt").read_text(encoding="utf-8")
    _save_one(app, company="Acme", title="Manager")
    folders = sorted((tmp_path / "Applied").iterdir())
    assert len(folders) == 2
    assert (first / "resume.txt").read_text(encoding="utf-8") == before
    assert len(manager.get_all_applications()) == 2


def test_output_path_and_default_resume_lookup_unchanged():
    from config.settings import APPLICATIONS_PATH, OUTPUT_PATH

    assert OUTPUT_PATH == Path("output")
    assert APPLICATIONS_PATH == Path("Applied")
    assert OUTPUT_PATH / "default_resume.txt" == Path("output") / "default_resume.txt"
    assert tkinter_app.OUTPUT_PATH == Path("output")
    assert tkinter_app.APPLICATIONS_PATH == Path("Applied")


def test_empty_after_sanitize_falls_back_to_filing_labels():
    assert build_output_base_name("...", "...", TIMESTAMP) == (
        "Unknown_company_Untitled_posting_" + TIMESTAMP
    )
    assert build_output_base_name("", "", TIMESTAMP) == (
        "Unknown_company_Untitled_posting_" + TIMESTAMP
    )
    assert build_output_base_name("", "Manager", TIMESTAMP) == (
        "Unknown_company_Manager_" + TIMESTAMP
    )
    assert build_output_base_name("Acme", "...", TIMESTAMP) == (
        "Acme_Untitled_posting_" + TIMESTAMP
    )


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
