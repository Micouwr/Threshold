#!/usr/bin/env python3
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.

"""Filing label tests. Offline, no live API calls, fixed strings only."""

import sys
from pathlib import Path

from jinja2 import Environment

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from grounding import check_grounding, extract_source_facts
from tailor import (
    FILING_COMPANY_LABEL,
    FILING_TITLE_LABEL,
    apply_confirmation,
    build_output_base_name,
    find_evidence,
    load_prompt_template,
    resolve_job_details,
    verify_verbatim,
)

FIXTURES = Path(__file__).parent / "fixtures"

JD_GOLDEN = "Senior Manager, Technical Operations (remote). 10+ years leading support operations. Own knowledge management strategy. Documentation platforms (Document360/Confluence) preferred. AI governance familiarity a plus."
RESUME_GOLDEN = "WILLIAM RYAN MICOU, Technical Operations Leader, 20+ years. Built Document360 knowledge base cutting dealer questions from 100 to 65/day. Created MillBox 101 training cutting ramp-up from 1 month to 2 weeks."

UNKNOWN_RULE = "Do not take names from the job description text."
PLACEHOLDERS = ("Target Company", "Target Role", FILING_TITLE_LABEL, FILING_COMPANY_LABEL)


def _render(role_level, title, company, title_known, company_known):
    template = load_prompt_template(role_level)
    return template.render(
        role_level=role_level,
        company_name=company,
        job_title=title,
        job_description=JD_GOLDEN,
        resume_text=RESUME_GOLDEN,
        company_known=company_known,
        job_title_known=title_known,
    )


def test_known_values_pass_through():
    details = resolve_job_details("Senior Manager", "Acme")
    assert details["prompt_title"] == "Senior Manager"
    assert details["prompt_company"] == "Acme"
    assert details["filing_title"] == "Senior Manager"
    assert details["filing_company"] == "Acme"
    assert details["title_known"] is True
    assert details["company_known"] is True


def test_blank_values_resolve_to_unknown():
    for blank in ("", "   ", None):
        details = resolve_job_details(blank, blank)
        assert details["prompt_title"] == ""
        assert details["prompt_company"] == ""
        assert details["filing_title"] == FILING_TITLE_LABEL
        assert details["filing_company"] == FILING_COMPANY_LABEL
        assert details["title_known"] is False
        assert details["company_known"] is False


def test_partial_unknown_title_only():
    details = resolve_job_details("Senior Manager", "")
    assert details["prompt_title"] == "Senior Manager"
    assert details["prompt_company"] == ""
    assert details["filing_title"] == "Senior Manager"
    assert details["filing_company"] == FILING_COMPANY_LABEL
    assert details["title_known"] is True
    assert details["company_known"] is False


def test_partial_unknown_company_only():
    details = resolve_job_details("", "Acme")
    assert details["prompt_title"] == ""
    assert details["prompt_company"] == "Acme"
    assert details["filing_title"] == FILING_TITLE_LABEL
    assert details["filing_company"] == "Acme"
    assert details["title_known"] is False
    assert details["company_known"] is True


def test_no_placeholder_strings_in_unknown_rendering():
    for role_level in ("Standard", "Senior"):
        rendered = _render(role_level, "", "", False, False)
        for placeholder in PLACEHOLDERS:
            assert placeholder not in rendered


def test_unknown_instruction_present():
    for role_level in ("Standard", "Senior"):
        rendered = _render(role_level, "", "", False, False)
        assert UNKNOWN_RULE in rendered
        assert "Do not invent them." in rendered


def test_unknown_wording_only_on_unknown_side():
    rendered = _render("Standard", "", "Acme", False, True)
    assert "at Acme." in rendered
    assert "Job Title: not provided." in rendered
    assert "The hiring company was not named" not in rendered
    assert UNKNOWN_RULE in rendered

    rendered = _render("Standard", "Senior Manager", "", True, False)
    assert "Job Title: Senior Manager" in rendered
    assert "The hiring company was not named in the posting." in rendered
    assert "at Acme" not in rendered

    rendered = _render("Senior", "", "Acme", False, True)
    assert "for Acme." in rendered
    assert "for Senior Manager role" not in rendered

    rendered = _render("Senior", "Senior Manager", "", True, False)
    assert "for Senior Manager role" in rendered
    assert "for Acme" not in rendered


def test_known_rendering_unchanged():
    for role_level, fixture in (("Standard", "known_system.txt"), ("Senior", "known_senior.txt")):
        rendered = _render(role_level, "Senior Manager", "Acme", True, True)
        expected = (FIXTURES / fixture).read_text(encoding="utf-8")
        assert rendered == expected


def test_grounding_check_with_unknown_targets():
    source = "Senior Manager with 20 years experience.\nSkills: Python, SQL.\nExperience: Led a team, delivered systems."
    facts = extract_source_facts(source)
    tailored = "JOHN DOE\n## PROFESSIONAL SUMMARY\nSenior Manager with 20 years experience. Skills include Python and SQL."
    for target_company, target_title in ((None, None), ("", ""), ("Acme", "Senior Manager")):
        result = check_grounding(
            facts, tailored, None,
            target_company=target_company, target_job_title=target_title,
        )
        assert result["flags"] == []


def test_filing_filename():
    assert build_output_base_name("Unknown company", "Untitled posting", "20261115_153000") == "Unknown_company_Untitled_posting_20261115_153000"
    assert build_output_base_name("Acme", "Senior Manager", "20261115_153000") == "Acme_Senior_Manager_20261115_153000"
    assert build_output_base_name("A/B Corp", "Manager", "20261115_153000") == "A_B_Corp_Manager_20261115_153000"


def test_whitespace_is_unknown():
    details = resolve_job_details("   ", "Acme")
    assert details["prompt_title"] == ""
    assert details["filing_title"] == FILING_TITLE_LABEL
    assert details["title_known"] is False
    assert details["prompt_company"] == "Acme"
    assert details["company_known"] is True


def test_custom_template_safety():
    env = Environment()
    template = env.from_string("Role: {{ job_title }} at {{ company_name }}. Level: {{ role_level }}.")
    rendered = template.render(
        role_level="Standard",
        company_name="",
        job_title="",
        job_description=JD_GOLDEN,
        resume_text=RESUME_GOLDEN,
        company_known=False,
        job_title_known=False,
    )
    assert "None" not in rendered
    for placeholder in PLACEHOLDERS:
        assert placeholder not in rendered

    flagged = env.from_string("{% if company_known %}{{ company_name }}{% else %}unnamed{% endif %}")
    assert flagged.render(company_name="", company_known=False) == "unnamed"


def test_verbatim_verification():
    assert verify_verbatim("Acme", "We at Acme are hiring.") is True
    assert verify_verbatim("acme", "We at ACME are hiring.") is True
    assert verify_verbatim("Senior  Manager", "Senior\nManager role open.") is True
    assert verify_verbatim("Acme", "We are hiring.") is False
    assert verify_verbatim("", "We at Acme are hiring.") is False
    assert verify_verbatim("   ", "We at Acme are hiring.") is False
    assert verify_verbatim("Acme Corp", "Acme is hiring.") is False
    assert verify_verbatim("Unknown", "The unknown candidate will be reviewed.") is False
    assert verify_verbatim("UNKNOWN", "The unknown candidate will be reviewed.") is False


def test_non_verbatim_extraction_discarded():
    job_description = "We are hiring a manager. The unknown candidate will be reviewed."
    assert verify_verbatim("Globex", job_description) is False
    assert apply_confirmation("Globex", job_description, True) == ""
    assert apply_confirmation("Unknown", job_description, True) == ""
    details = resolve_job_details("", "")
    assert details["title_known"] is False
    assert details["company_known"] is False


def test_confirmation_gating():
    job_description = "Acme is hiring a Senior Manager for technical operations."
    confirmed = apply_confirmation("Acme", job_description, True)
    assert resolve_job_details("", confirmed)["company_known"] is True
    assert resolve_job_details("", confirmed)["prompt_company"] == "Acme"

    declined = apply_confirmation("Acme", job_description, False)
    assert declined == ""
    details = resolve_job_details("", declined)
    assert details["company_known"] is False
    assert details["filing_company"] == FILING_COMPANY_LABEL

    unverified = apply_confirmation("Globex", job_description, True)
    assert unverified == ""
    assert resolve_job_details("", unverified)["company_known"] is False


def test_evidence_sentence():
    job_description = "First sentence here. Acme is hiring a manager. Last sentence here."
    assert find_evidence("Acme", job_description) == "Acme is hiring a manager."

    long_text = "x" * 500 + " Acme " + "y" * 500
    evidence = find_evidence("Acme", long_text)
    assert "Acme" in evidence
    assert len(evidence) <= 310

    assert find_evidence("Globex", job_description) == ""
    assert find_evidence("", job_description) == ""
    assert find_evidence("Acme", "") == ""
