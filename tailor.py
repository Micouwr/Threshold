# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.

import os
import re
from pathlib import Path
import google.generativeai as genai
from jinja2 import Environment, FileSystemLoader

from config.settings import GEMINI_MODEL
from grounding import check_grounding, extract_source_facts

PROMPTS_DIR = Path(__file__).parent / "prompts" / "system"
USER_PROMPTS_DIR = Path(__file__).parent / "prompts" / "user"

# Filing labels for unknown job details. These name saved files and
# saved records only. They never enter a prompt or a document.
FILING_TITLE_LABEL = "Untitled posting"
FILING_COMPANY_LABEL = "Unknown company"

# Longest folder name the app writes. The timestamp suffix is never cut.
MAX_FOLDER_NAME_LENGTH = 120

# Sentinel returned by AI extraction when it cannot determine a value.
# It is never a real name and must never verify against posting text.
_UNKNOWN_SENTINEL = "unknown"


def _normalize_text(text):
    """Lowercase and collapse whitespace for comparison."""
    return " ".join((text or "").split()).casefold()


def resolve_job_details(job_title, company_name):
    """Split raw title and company into prompt values and filing values.

    Prompt values go to the model: the real value when known, an empty
    string when unknown. Filing values name saved files and records:
    the real value when known, the fixed filing label when unknown.
    Blank, whitespace only, and None inputs are unknown.
    """
    title = (job_title or "").strip()
    company = (company_name or "").strip()
    title_known = bool(title)
    company_known = bool(company)
    return {
        "prompt_title": title,
        "prompt_company": company,
        "filing_title": title if title_known else FILING_TITLE_LABEL,
        "filing_company": company if company_known else FILING_COMPANY_LABEL,
        "title_known": title_known,
        "company_known": company_known,
    }


def verify_verbatim(value, job_description):
    """Check that a value appears word for word in the posting text.

    Comparison ignores case and repeated whitespace. The extraction
    sentinel is never accepted, even if the word appears in the text.
    """
    normalized_value = _normalize_text(value)
    if not normalized_value or normalized_value == _UNKNOWN_SENTINEL:
        return False
    return normalized_value in _normalize_text(job_description)


def apply_confirmation(extracted_value, job_description, confirmed):
    """Return an extracted value only when verified and confirmed.

    The value must appear verbatim in the posting text and the user
    must have confirmed it. Every other path returns blank, which
    resolve_job_details treats as unknown.
    """
    if confirmed and verify_verbatim(extracted_value, job_description):
        return (extracted_value or "").strip()
    return ""


def find_evidence(value, job_description):
    """Return the sentence containing a verified value, for display.

    Only called with values that passed verify_verbatim. When sentence
    boundaries cannot be found cleanly, returns surrounding text that
    still contains the match, capped so a long posting does not fill
    the dialog. Returns an empty string when the value is not found.
    """
    words = (value or "").split()
    if not words or not job_description:
        return ""
    pattern = re.compile(r"\s+".join(re.escape(word) for word in words), re.IGNORECASE)
    match = pattern.search(job_description)
    if not match:
        return ""
    start = match.start()
    end = match.end()
    left = max(
        job_description.rfind(".", 0, start),
        job_description.rfind("!", 0, start),
        job_description.rfind("?", 0, start),
        job_description.rfind("\n", 0, start),
    )
    left = left + 1 if left != -1 else 0
    ends = [i for i in (
        job_description.find(".", end),
        job_description.find("!", end),
        job_description.find("?", end),
        job_description.find("\n", end),
    ) if i != -1]
    right = min(ends) + 1 if ends else len(job_description)
    if right - left > 300:
        left = max(start - 150, 0)
        right = min(end + 150, len(job_description))
    return job_description[left:right].strip()


def sanitize_path_component(value):
    """Make one value safe as a file or folder name on Windows.

    Illegal characters and control characters become underscores,
    spaces become underscores, and trailing dots and spaces are
    stripped, which Windows forbids at the end of a name.
    """
    cleaned = []
    for char in (value or "").strip():
        if char in '<>:"/\\|?*' or ord(char) < 32 or char == " ":
            cleaned.append("_")
        else:
            cleaned.append(char)
    return "".join(cleaned).rstrip(". ")


def build_output_base_name(company, job_title, timestamp):
    """Build the shared base name for one application's saved files.

    Both parts are sanitized for use as a file or folder name, and
    values that sanitize to empty fall back to the filing labels.
    The name is capped so the timestamp suffix always survives.
    """
    safe_company = sanitize_path_component(company)
    if not safe_company:
        safe_company = sanitize_path_component(FILING_COMPANY_LABEL)
    safe_title = sanitize_path_component(job_title)
    if not safe_title:
        safe_title = sanitize_path_component(FILING_TITLE_LABEL)
    head = f"{safe_company}_{safe_title}"
    suffix = f"_{timestamp}"
    if len(head) + len(suffix) > MAX_FOLDER_NAME_LENGTH:
        head = head[:MAX_FOLDER_NAME_LENGTH - len(suffix)]
    return f"{head}{suffix}"

def load_prompt_template(role_level="Standard"):
    """Load Jinja2 prompt template for role level."""
    env = Environment(loader=FileSystemLoader(str(PROMPTS_DIR)))
    
    # Map roles to template files
    template_map = {
        "Standard": "system.txt.j2",
        "Senior": "senior.txt.j2",
        "Lead": "senior.txt.j2",
        "Principal": "senior.txt.j2"
    }
    
    template_name = template_map.get(role_level, "system.txt.j2")
    return env.get_template(template_name)

def load_user_prompt_template(prompt_name="custom_template.txt.j2"):
    """Load user-created prompt template."""
    if not (USER_PROMPTS_DIR / prompt_name).exists():
        return None
    
    env = Environment(loader=FileSystemLoader(str(USER_PROMPTS_DIR)))
    return env.get_template(prompt_name)

def process_and_tailor_from_gui(resume_text, job_description, role_level="Standard", custom_prompt=None, job_title=None, company_name=None):
    """
    Process and tailor a resume for a job application from GUI.
    
    Args:
        resume_text: Text content of the resume
        job_description: Job description text
        role_level: Role level for template selection
        custom_prompt: Optional custom prompt template name
        job_title: Job title (from GUI entry or AI extraction)
        company_name: Company name (from GUI entry or AI extraction)
        
    Returns:
        Dict with resume_text, cover_letter, and grounding_flags keys.
        grounding_flags is a list of warnings, empty when clean.
    """
    # Load prompt template
    if custom_prompt:
        template = load_user_prompt_template(custom_prompt)
    else:
        template = load_prompt_template(role_level)
    
    if not template:
        raise Exception("Failed to load prompt template")
    
    # Resolve known vs unknown before rendering. Prompt values carry
    # empty strings for unknown fields, never placeholder names.
    details = resolve_job_details(job_title, company_name)
    prompt_title = details["prompt_title"]
    prompt_company = details["prompt_company"]

    # Render prompt with variables
    prompt = template.render(
        role_level=role_level,
        company_name=prompt_company,
        job_title=prompt_title,
        job_description=job_description,
        resume_text=resume_text,
        company_known=details["company_known"],
        job_title_known=details["title_known"]
    )
    
    # Initialize Gemini with timeout settings
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise Exception("GEMINI_API_KEY not found in environment")
    
    genai.configure(api_key=api_key)
    
    model = genai.GenerativeModel(GEMINI_MODEL)
    
    # Call Gemini API with a fixed low temperature to reduce run-to-run variability in tailoring
    response = model.generate_content(
        prompt,
        generation_config=genai.GenerationConfig(temperature=0.1),
        request_options={'timeout': 120}
    )
    
    # Parse response (extract resume and cover letter)
    response_text = response.text.strip()
    
    # Look for our delimiters
    if "[COVER LETTER]" in response_text and "[TAILORING_COMPLETE]" in response_text:
        # Extract content between delimiters
        start_idx = response_text.find("[TAILORING_COMPLETE]") + len("[TAILORING_COMPLETE]")
        cover_letter_idx = response_text.find("[COVER LETTER]")
        end_idx = response_text.find("[END_APPLICATION_MATERIALS]")
        
        if cover_letter_idx != -1 and end_idx != -1 and start_idx < cover_letter_idx < end_idx:
            resume_tailored = response_text[start_idx:cover_letter_idx].strip()
            cover_letter = response_text[cover_letter_idx + len("[COVER LETTER]"):end_idx].strip()
        else:
            # Fallback to simple splitting if delimiters are malformed
            parts = response_text.split("[COVER LETTER]", 1)
            resume_tailored = parts[0].replace("[TAILORING_COMPLETE]", "").strip()
            cover_letter = parts[1].replace("[END_APPLICATION_MATERIALS]", "").strip() if len(parts) > 1 else "Cover letter not generated."
    elif "\n\nCOVER LETTER:\n\n" in response_text:
        # Handle old format for backward compatibility
        sections = response_text.split("\n\nCOVER LETTER:\n\n")
        resume_tailored = sections[0].strip()
        cover_letter = sections[1].strip() if len(sections) > 1 else "Cover letter not generated."
    else:
        # If no clear delimiters, assume entire response is the resume
        resume_tailored = response_text
        cover_letter = "Cover letter not generated. Please try again or contact support."
    
    # Clean up any remaining delimiters
    resume_tailored = resume_tailored.replace("[TAILORING_COMPLETE]", "").strip()
    cover_letter = cover_letter.replace("[END_APPLICATION_MATERIALS]", "").strip()

    # Grounding check, run in code on every output. A flag is a warning, not a block.
    # If the check itself fails, return one error flag so the user
    # reviews it instead of saving silently.
    try:
        source_facts = extract_source_facts(resume_text)
        grounding = check_grounding(
            source_facts, resume_tailored, cover_letter,
            target_company=prompt_company, target_job_title=prompt_title,
        )
        grounding_flags = grounding.get("flags", [])
    except Exception as e:
        grounding_flags = [{
            "kind": "error",
            "value": str(e),
            "where": "resume",
            "line": "",
            "source_note": "grounding check failed, needs human review",
        }]

    return {
        "resume_text": resume_tailored,
        "cover_letter": cover_letter,
        "grounding_flags": grounding_flags,
    }
