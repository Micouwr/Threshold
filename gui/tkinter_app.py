# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.

import tkinter as tk
from tkinter import messagebox, filedialog
import customtkinter as ctk
import json
import os
import sys
import tempfile
import threading
import queue
import re
import subprocess
from pathlib import Path
from datetime import datetime
from dotenv import load_dotenv
import logging

# Add project root to Python path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "utils"))

from config.settings import APPLICATIONS_PATH, OUTPUT_PATH, MIN_MATCH_THRESHOLD
from database import DatabaseManager
from tailor import apply_confirmation, build_output_base_name, find_evidence, process_and_tailor_from_gui, resolve_job_details, verify_verbatim
from models.resume_model import ResumeModel
from AI.match_analyzer import analyze_match, extract_job_details
from grounding import check_grounding, extract_source_facts
from resume_formatter import (
    DEFAULT_STYLE, SIZE_RANGES, SIZE_STEP, STYLE_FONTS,
    format_resume_file, parse_structured_resume, resolve_style,
    separate_page_counts, split_bold_runs, style_spacing,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

# Dashboard palette, from the approved v2 mockups.
NAV_BG = "#151F35"
NAV_CARD_BG = "#232F4B"
NAV_TEXT = "#CBD5E1"
NAV_ACTIVE_BG = "#2E3B5C"
NAV_MUTED = "#94A3B8"
PAGE_BG = "#F1F4F8"
CARD_BG = "#FFFFFF"
CARD_BORDER = "#E2E8F0"
INK = "#0F172A"
BODY_TEXT = "#334155"
MUTED_TEXT = "#64748B"
BLUE = "#2563EB"
BLUE_HOVER = "#1D4ED8"
GREEN = "#16A34A"
GREEN_BG = "#DCFCE7"
GREEN_TEXT = "#15803D"
GREEN_BOX = "#F0FDF4"
AMBER = "#D97706"
AMBER_BG = "#FEF3C7"
AMBER_TEXT = "#92400E"
AMBER_BOX = "#FFFBEB"
RED = "#DC2626"
RED_BG = "#FEE2E2"
RED_TEXT = "#B91C1C"
GRAY_BG = "#E2E8F0"
GRAY_TEXT = "#475569"
TRACK_BG = "#E2E8F0"
ENTRY_BORDER = "#CBD5E1"
ROW_SELECTED_BG = "#EFF6FF"
FLAG_HIGHLIGHT = "#FEF3C7"

# Verdict definitions, quoted from the match analysis prompt.
VERDICT_DEFINITIONS = {
    "STRONG": "the resume clearly covers the core requirements",
    "MODERATE": "plausible fit but with notable gaps",
    "WEAK": "significant gaps against core requirements",
}

# Role level definitions, carried over from the old Job Management tab.
# Shown by the Role levels button; the old hover tooltip did not survive
# the move to CustomTkinter composite widgets.
ROLE_HELP_TEXT = """ROLE LEVEL DEFINITIONS & USAGE:

STANDARD (0-5 years experience):
* Focus on core technical skills and direct contributions
* Primary responsibilities include hands-on work and task execution
* Limited supervision with clear direction from managers

SENIOR (5-10 years experience):
* Demonstrated expertise in core technologies and methodologies
* Mentors junior team members and provides technical guidance
* Contributes to architectural decisions and project planning
* Works independently with minimal supervision

LEAD (8-15 years experience):
* Manages teams or significant project components
* Responsible for resource allocation and timeline management
* Interfaces with stakeholders and translates business needs
* Drives process improvements and best practices

PRINCIPAL (12+ years experience):
* Recognized expert and thought leader in the field
* Sets technical direction for large-scale initiatives
* Influences organizational strategy and innovation
* Represents company externally at conferences and industry events

HOW TO CHOOSE ROLE LEVEL:
* Match the role level to the job posting requirements
* When in doubt, start with STANDARD and adjust based on match scores
* Higher role levels require demonstrated leadership experience

RELATIONSHIP TO CUSTOM PROMPTS:
* Role level determines base template used for tailoring
* A selected custom prompt replaces the role-level template for this run
* Leave Custom Prompt on None to use the role-level template

BEST PRACTICES:
* Use role level for general experience level matching
* Use custom prompts for specific company/role requirements
* Test both together to ensure desired results"""

SCORE_DEFINITION_LINE = "Score is the model's read of how closely the resume covers what the posting asks for, 0 to 100. Evidence and gaps are its reasons."

# Size controls in the review style card, in document order: element key,
# label shown beside the control.
SIZE_LABELS = (
    ("name", "Name"),
    ("tagline", "Tagline"),
    ("contact", "Contact"),
    ("section", "Section"),
    ("job", "Job title"),
    ("job_meta", "Job dates"),
    ("body", "Body"),
)


def strip_preview_markers(line):
    """Strip structure markers from one raw resume line so it can be
    matched against the formatted preview, where markers are gone:
    leading ## / ### marks, bullet markers, a wrapping pair of single
    asterisks (job meta lines), and ** bold markers."""
    s = line.strip()
    for prefix in ("### ", "## "):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
            break
    if s.startswith("- ") or s.startswith("\u2022 "):
        s = s[2:].strip()
    if len(s) > 2 and s.startswith("*") and s.endswith("*") and s.count("*") == 2:
        s = s[1:-1].strip()
    return s.replace("**", "").strip()


def _size_text(value):
    """A point size for a control: 22, not 22.0; 10.5 stays 10.5."""
    return f"{value:g}"


def _pages_text(count):
    """A page count with the right noun: 1 page, 2 pages."""
    return f"{count} page" if count == 1 else f"{count} pages"


class JobAppTkinter:
    def __init__(self, master=None):
        self.master = master
        self.master.title("Threshold - Intelligent Resume Tailoring Tool")
        self.master.geometry("1050x750")

        # Set window icon if available
        self._set_window_icon()

        # Initialize models and database
        self.db_manager = DatabaseManager()
        self.resume_model = ResumeModel()
        self.selected_resume_path = None
        self._selected_resume_name = None
        self.active_resume_id = None

        # Ensure output directory exists
        os.makedirs(OUTPUT_PATH, exist_ok=True)

        # Create default resume if none exists
        self._ensure_default_resume()

        # Queue for thread communication
        self.tailoring_queue = queue.Queue()
        # Log messages queue here so worker threads never touch widgets.
        self._log_queue = queue.Queue()

        # Initialize match analysis variables
        self.match_data = None
        # Inputs the stored match was computed from; used to spot a stale score
        self._match_job_description = None
        self._match_resume_text = None

        # Initialize processing state
        self._processing = False

        # Initialize current threshold value
        self.current_threshold = MIN_MATCH_THRESHOLD

        # Review state. Set when a tailoring run finishes, cleared when the
        # review is saved, discarded, or left. No review is resumable.
        self._pending_review = None

        # Working style for the open review. Fresh default on every new
        # review; edits apply to that application only and save with it.
        self._review_style = None
        # Flag identities whose missed highlight was already logged, so a
        # style tweak does not repeat the same warning on every refresh.
        self._logged_highlight_misses = set()
        # Size entry variables for the review style card, rebuilt per render.
        self._review_size_vars = {}

        # Session gate history. Nothing persists this yet; the decision log
        # is roadmap item 10 and is not built. Counts reset on close.
        self._recent_analyses = []
        self._session_tailored = 0
        self._selected_app_id = None

        # Log rows, capped so a long session does not grow widgets forever.
        self._log_rows = []

        # View bookkeeping
        self._views = {}
        self._nav_buttons = {}
        self._current_view = "overview"

        # Fonts, created once the root window exists.
        self._font_title = ctk.CTkFont(size=22, weight="bold")
        self._font_subtitle = ctk.CTkFont(size=12)
        self._font_card_title = ctk.CTkFont(size=15, weight="bold")
        self._font_section = ctk.CTkFont(size=11, weight="bold")
        self._font_body = ctk.CTkFont(size=12)
        self._font_small = ctk.CTkFont(size=11)
        self._font_mono = ctk.CTkFont(family="Courier New", size=11)
        self._font_mono_small = ctk.CTkFont(family="Courier New", size=10)
        self._font_big_score = ctk.CTkFont(size=34, weight="bold")
        self._font_score = ctk.CTkFont(size=22, weight="bold")
        self._font_pill = ctk.CTkFont(size=10, weight="bold")
        self._font_nav = ctk.CTkFont(size=13)
        self._font_nav_active = ctk.CTkFont(size=13, weight="bold")
        self._font_button = ctk.CTkFont(size=13, weight="bold")
        self._font_button_small = ctk.CTkFont(size=12, weight="bold")

        # Initialize UI
        self._build_shell()

        # Check for API key
        self._check_api_key()

        # Start queue checker
        self._check_queue()

    def _set_window_icon(self):
        """Set the window icon for the application"""
        try:
            # Try different icon formats based on platform
            icon_path = Path(__file__).parent.parent / "assets"
            
            # Try PNG format first for cross-platform compatibility (macOS prefers this)
            png_path = icon_path / "Threshold.png"
            if png_path.exists() and png_path.stat().st_size > 0:  # Check if file is not empty
                icon_image = tk.PhotoImage(file=str(png_path))
                self.master.iconphoto(True, icon_image)
                return
            
            # Try Threshold ICO format (Windows)
            threshold_ico = icon_path / "Threshold.ico"
            if threshold_ico.exists():
                self.master.iconbitmap(str(threshold_ico))
                return
            
            # Try legacy ICO format (Windows)
            ico_path = icon_path / "icon.ico"
            if ico_path.exists():
                self.master.iconbitmap(str(ico_path))
                return
            
            # Fallback to computer.png
            fallback_png = icon_path / "computer.png"
            if fallback_png.exists() and fallback_png.stat().st_size > 0:  # Check if file is not empty
                icon_image = tk.PhotoImage(file=str(fallback_png))
                self.master.iconphoto(True, icon_image)
                return
                
        except Exception:
            # Silently fail if icon can't be set - not critical
            pass
    def _ensure_default_resume(self):
        """Create default resume if no resumes exist in database"""
        resumes = self.resume_model.list_resumes()
        
        if not resumes:
            default_resume_text = """JOHN DOE
AI Developer & Automation Specialist
Louisville, KY | johndoe@example.com | (555) 123-4567 | linkedin.com/in/johndoe | github.com/johndoe

PROFESSIONAL SUMMARY
Strategic AI Designer and Orchestrator with expertise in architecting intelligent automation solutions and cross-platform applications. Proven track record of designing AI systems that improve efficiency by up to 85%. Strong background in AI strategy, solution architecture, and team leadership utilizing GPT APIs and modern AI platforms.

CORE COMPETENCIES
AI Strategy & Design: Solution architecture, system design, strategic planning
AI Platforms & Tools: GPT-4 API, LangChain, cloud AI services, prompt engineering
Leadership & Collaboration: Team guidance, stakeholder communication, project orchestration
Business Alignment: Requirements translation, ROI optimization, outcome-focused design
Process Optimization: Workflow automation, efficiency improvement, performance metrics
Cross-Platform Solutions: Application design, deployment strategies, user experience

PROFESSIONAL EXPERIENCE

Lead AI Strategist | Tech Innovations Inc. | 2022-Present
- Developed AI-powered resume tailoring system using GPT-4 API, reducing application time by 80%
- Implemented cross-platform desktop application with PyInstaller for 500+ users
- Created automated job application bot that increased interview rate by 3x
- Led team of 3 developers in building machine learning pipeline

Full Stack Developer | Automation Solutions Corp. | 2020-2022
- Architected web scraping automation tools that processed 10,000+ job postings daily
- Designed API integration strategy for LinkedIn, Indeed, and other platforms
- Developed database architecture for candidate tracking and analytics
- Directed cross-platform deployment strategy for Windows, macOS, and Linux

AI Design Specialist | Machine Learning Startup | 2019-2020
- Designed predictive models architecture for applicant tracking systems (ATS)
- Created NLP solution framework for resume optimization
- Built custom algorithm architecture for job matching and candidate ranking

EDUCATION
Bachelor of Science in Computer Science
University of California, Berkeley | 2019
Relevant Coursework: Machine Learning, AI Systems, Data Structures, Algorithms

KEY PROJECTS
Threshold - AI Resume Tailorer
- Designed intelligent resume tailoring system using GPT-4 API
- Architected cross-platform solution for Windows, macOS, and Linux
- Orchestrated development process with technical team

Enterprise Automation Suite
- Designed automation architecture for job search and application tracking
- Directed integration with 15+ job boards via API and web services
- Managed cross-platform deployment strategy

AI Performance Optimizer
- Designed machine learning model architecture for resume analysis
- Created optimization framework for ATS performance and keyword targeting
- Guided implementation with measurable 90% user satisfaction

PROFESSIONAL DEVELOPMENT
- Continuous learning in AI strategy and emerging technologies
- Active participant in AI leadership and design communities
- Member: AI Strategy Association, Technology Leadership Network

REFERENCES
Available upon request. Portfolio of designed solutions and architectural diagrams accessible via repository.
"""
            
            # Save to file
            default_path = OUTPUT_PATH / "default_resume.txt"
            with open(default_path, 'w', encoding='utf-8') as f:
                f.write(default_resume_text)
            
            # Add to database
            self.resume_model.add_resume(str(default_path), "Default Resume", is_active=True)
            logging.info("Default resume created successfully")

    def _build_shell(self):
        """Build the navigation rail, status strip, and view holder."""
        self.master.grid_columnconfigure(0, weight=0)
        self.master.grid_columnconfigure(1, weight=1)
        self.master.grid_rowconfigure(0, weight=1)

        nav = ctk.CTkFrame(self.master, fg_color=NAV_BG, corner_radius=0, width=190)
        nav.grid(row=0, column=0, sticky="nsew")
        nav.grid_propagate(False)
        nav.grid_columnconfigure(0, weight=1)
        self._build_nav(nav)

        content = ctk.CTkFrame(self.master, fg_color=PAGE_BG, corner_radius=0)
        content.grid(row=0, column=1, sticky="nsew")
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(0, weight=0)
        content.grid_rowconfigure(1, weight=1)

        self._status_strip = self._build_status_strip(content)
        self._status_strip.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))

        holder = ctk.CTkFrame(content, fg_color=PAGE_BG, corner_radius=0)
        holder.grid(row=1, column=0, sticky="nsew")
        holder.grid_columnconfigure(0, weight=1)
        holder.grid_rowconfigure(0, weight=1)

        builders = [
            ("overview", self._build_overview_view),
            ("new", self._build_new_application_view),
            ("applications", self._build_applications_view),
            ("resumes", self._build_resumes_view),
            ("prompts", self._build_prompts_view),
            ("settings", self._build_settings_view),
            ("logs", self._build_logs_view),
            ("review", self._build_review_view),
        ]
        for name, builder in builders:
            view = ctk.CTkFrame(holder, fg_color=PAGE_BG, corner_radius=0)
            view.grid(row=0, column=0, sticky="nsew")
            builder(view)
            self._views[name] = view

        self._refresh_status_strip()
        self._show_view("overview")

    def _build_nav(self, nav):
        """Fill the dark navigation rail."""
        header = ctk.CTkFrame(nav, fg_color=NAV_BG, corner_radius=0)
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(20, 4))
        mark = ctk.CTkFrame(header, fg_color=CARD_BG, corner_radius=6, width=36, height=28)
        mark.grid(row=0, column=0, sticky="w")
        mark.grid_propagate(False)
        left_door = ctk.CTkFrame(mark, fg_color=NAV_BG, corner_radius=0, width=8, height=18)
        left_door.place(x=7, y=5)
        right_door = ctk.CTkFrame(mark, fg_color=NAV_BG, corner_radius=0, width=8, height=18)
        right_door.place(x=21, y=5)
        ctk.CTkLabel(header, text="Threshold", font=ctk.CTkFont(size=20, weight="bold"),
                     text_color=CARD_BG, anchor="w").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ctk.CTkLabel(header, text="Governed resume tailoring", font=self._font_small,
                     text_color=NAV_TEXT, anchor="w").grid(row=2, column=0, sticky="w")

        items = [
            ("overview", "Overview"),
            ("new", "New Application"),
            ("applications", "Applications"),
            ("resumes", "Resumes"),
            ("prompts", "Prompts"),
            ("settings", "Settings"),
            ("logs", "Logs"),
        ]
        nav_list = ctk.CTkFrame(nav, fg_color=NAV_BG, corner_radius=0)
        nav_list.grid(row=1, column=0, sticky="ew", padx=10, pady=(20, 0))
        nav_list.grid_columnconfigure(0, weight=1)
        for row, (name, label) in enumerate(items):
            button = ctk.CTkButton(nav_list, text=label, font=self._font_nav,
                                   fg_color="transparent", text_color=NAV_TEXT,
                                   hover_color=NAV_CARD_BG, anchor="w", height=36,
                                   corner_radius=8,
                                   command=lambda n=name: self._show_view(n))
            button.grid(row=row, column=0, sticky="ew", pady=2)
            self._nav_buttons[name] = button

        nav.grid_rowconfigure(2, weight=1)
        spacer = ctk.CTkFrame(nav, fg_color=NAV_BG, corner_radius=0)
        spacer.grid(row=2, column=0, sticky="nsew")

        card = ctk.CTkFrame(nav, fg_color=NAV_CARD_BG, corner_radius=10)
        card.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 16))
        card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(card, text="THRESHOLD", font=self._font_section,
                     text_color=NAV_MUTED, anchor="w").grid(row=0, column=0, sticky="w",
                                                            padx=12, pady=(12, 0))
        self._nav_threshold_value = ctk.CTkLabel(card, text="", font=self._font_button,
                                                 text_color=CARD_BG, anchor="w")
        self._nav_threshold_value.grid(row=1, column=0, sticky="w", padx=12, pady=(2, 0))
        self._nav_threshold_note = ctk.CTkLabel(card, text="", font=self._font_small,
                                                text_color=NAV_TEXT, anchor="w",
                                                wraplength=150, justify="left")
        self._nav_threshold_note.grid(row=2, column=0, sticky="w", padx=12, pady=(2, 12))

    def _build_status_strip(self, parent):
        """The merged 3-item status strip, always visible except in review."""
        strip = ctk.CTkFrame(parent, fg_color=CARD_BG, corner_radius=12,
                             border_width=1, border_color=CARD_BORDER)
        strip.grid_columnconfigure(0, weight=1)
        strip.grid_columnconfigure(1, weight=0)
        strip.grid_columnconfigure(2, weight=1)
        strip.grid_columnconfigure(3, weight=0)
        strip.grid_columnconfigure(4, weight=1)

        self._strip_resume_value = self._strip_item(strip, "ACTIVE RESUME", 0)
        self._strip_divider(strip, 1)
        self._strip_threshold_value = self._strip_item(strip, "THRESHOLD", 2)
        self._strip_divider(strip, 3)
        self._strip_match_value = self._strip_item(strip, "LAST MATCH AND GATE", 4)
        return strip

    def _strip_item(self, strip, label, column):
        frame = ctk.CTkFrame(strip, fg_color=CARD_BG, corner_radius=0)
        frame.grid(row=0, column=column, sticky="ew", padx=16, pady=10)
        ctk.CTkLabel(frame, text=label, font=self._font_section,
                     text_color=MUTED_TEXT, anchor="w").pack(anchor="w")
        value = ctk.CTkLabel(frame, text="", font=self._font_button,
                             text_color=INK, anchor="w")
        value.pack(anchor="w", pady=(2, 0))
        return value

    def _strip_divider(self, strip, column):
        divider = ctk.CTkFrame(strip, fg_color=CARD_BORDER, corner_radius=0, width=1, height=40)
        divider.grid(row=0, column=column, sticky="ns", pady=12)

    def _show_view(self, name):
        """Raise one view, refreshing the data it shows."""
        if (self._current_view == "review" and name != "review"
                and self._pending_review is not None):
            self._abandon_review()
        if name == "new":
            self._refresh_custom_prompt_choices()
            self._refresh_form_resume()
        elif name == "prompts":
            self._refresh_custom_prompt_choices()
        elif name == "overview":
            self._refresh_overview()
        elif name == "applications":
            self._refresh_applications_list()
        elif name == "resumes":
            self._refresh_resume_list()
        elif name == "logs":
            self._flush_log_queue()
        if name == "review":
            self._status_strip.grid_remove()
        else:
            self._status_strip.grid()
        self._views[name].tkraise()
        self._current_view = name
        nav_name = "new" if name == "review" else name
        for key, button in self._nav_buttons.items():
            if key == nav_name:
                button.configure(fg_color=NAV_ACTIVE_BG, text_color=CARD_BG,
                                 font=self._font_nav_active)
            else:
                button.configure(fg_color="transparent", text_color=NAV_TEXT,
                                 font=self._font_nav)

    def _card(self, parent):
        """A white rounded card on the page background."""
        return ctk.CTkFrame(parent, fg_color=CARD_BG, corner_radius=12,
                            border_width=1, border_color=CARD_BORDER)

    def _section_label(self, parent, text):
        return ctk.CTkLabel(parent, text=text, font=self._font_section,
                            text_color=MUTED_TEXT, anchor="w")

    def _pill(self, parent, text, kind):
        """A small rounded status pill. Kinds: green, amber, red, gray, blue."""
        colors = {
            "green": (GREEN_BG, GREEN_TEXT),
            "amber": (AMBER_BG, AMBER_TEXT),
            "red": (RED_BG, RED_TEXT),
            "gray": (GRAY_BG, GRAY_TEXT),
            "blue": (ROW_SELECTED_BG, BLUE),
        }
        bg, fg = colors.get(kind, colors["gray"])
        return ctk.CTkLabel(parent, text=text, font=self._font_pill,
                            fg_color=bg, text_color=fg, corner_radius=10,
                            padx=10, pady=2)

    def _primary_button(self, parent, text, command):
        return ctk.CTkButton(parent, text=text, command=command,
                             font=self._font_button, fg_color=BLUE,
                             hover_color=BLUE_HOVER, text_color=CARD_BG,
                             corner_radius=8, height=38)

    def _outline_button(self, parent, text, command):
        return ctk.CTkButton(parent, text=text, command=command,
                             font=self._font_button, fg_color=CARD_BG,
                             hover_color=PAGE_BG, text_color=INK,
                             border_width=1, border_color=ENTRY_BORDER,
                             corner_radius=8, height=38)

    def _gray_button(self, parent, text, command):
        return ctk.CTkButton(parent, text=text, command=command,
                             font=self._font_button, fg_color=GRAY_BG,
                             hover_color=ENTRY_BORDER, text_color=GRAY_TEXT,
                             corner_radius=8, height=38)

    def _amber_outline_button(self, parent, text, command):
        return ctk.CTkButton(parent, text=text, command=command,
                             font=self._font_button, fg_color=CARD_BG,
                             hover_color=AMBER_BG, text_color=AMBER_TEXT,
                             border_width=1, border_color=AMBER,
                             corner_radius=8, height=38)

    def _text_button(self, parent, text, command):
        return ctk.CTkButton(parent, text=text, command=command,
                             font=self._font_button_small, fg_color="transparent",
                             hover_color=PAGE_BG, text_color=BLUE,
                             corner_radius=8, height=30)

    def _view_title(self, parent, title, subtitle):
        ctk.CTkLabel(parent, text=title, font=self._font_title,
                     text_color=INK, anchor="w").pack(anchor="w")
        ctk.CTkLabel(parent, text=subtitle, font=self._font_subtitle,
                     text_color=MUTED_TEXT, anchor="w").pack(anchor="w", pady=(2, 0))

    def _active_resume_name(self):
        """Name of the active resume, or None when there is none."""
        try:
            active = self.resume_model.get_active_resume()
        except Exception:
            return None
        if not active:
            return None
        return active.get("name")

    def _refresh_status_strip(self):
        """Update the strip, the nav threshold card, and the form resume line."""
        if not hasattr(self, "_strip_resume_value"):
            return
        name = self._active_resume_name()
        self._strip_resume_value.configure(text=name if name else "No active resume")
        self._strip_threshold_value.configure(text=f"{self.current_threshold} to tailor")
        if self.match_data:
            score = self.match_data.get("overall_score", 0)
            verdict = self.match_data.get("verdict", "")
            gate = "gate open" if score >= self.current_threshold else "gate locked"
            self._strip_match_value.configure(text=f"Score {score}, {verdict}, {gate}")
        else:
            self._strip_match_value.configure(text="Not analyzed")
        self._nav_threshold_value.configure(text=f"{self.current_threshold} to tailor")
        self._nav_threshold_note.configure(
            text=f"Below {self.current_threshold}, tailoring stays locked.")
        self._refresh_form_resume()

    def _refresh_form_resume(self):
        """Update the read-only resume line on the New Application form."""
        if not hasattr(self, "_form_resume_entry"):
            return
        name = self._active_resume_name()
        self._form_resume_entry.configure(state="normal")
        self._form_resume_entry.delete(0, tk.END)
        self._form_resume_entry.insert(0, f"{name} (active)" if name else "No active resume")
        self._form_resume_entry.configure(state="disabled")

    def _score_bar(self, parent, height=10, show_axis=False):
        """A score bar with the gate marked. Returns refs for _update_score_bar."""
        refs = {}
        track = ctk.CTkFrame(parent, fg_color=TRACK_BG, corner_radius=5, height=height)
        track.pack(fill="x")
        track.pack_propagate(False)
        fill = ctk.CTkFrame(track, fg_color=GREEN, corner_radius=5)
        fill.place(x=0, y=0, relwidth=0, relheight=1.0)
        marker = ctk.CTkFrame(track, fg_color=INK, corner_radius=0, width=3,
                              height=height + 6)
        marker.place(relx=0.8, y=-3, anchor="n")
        refs["fill"] = fill
        refs["marker"] = marker
        refs["height"] = height
        if show_axis:
            axis = ctk.CTkFrame(parent, fg_color="transparent", corner_radius=0, height=20)
            axis.pack(fill="x", pady=(2, 0))
            axis.pack_propagate(False)
            ctk.CTkLabel(axis, text="0", font=self._font_small,
                         text_color=MUTED_TEXT).place(x=0, y=0, anchor="nw")
            ctk.CTkLabel(axis, text="100", font=self._font_small,
                         text_color=MUTED_TEXT).place(relx=1.0, y=0, anchor="ne")
            gate_label = ctk.CTkLabel(axis, text="", font=self._font_small,
                                      text_color=INK)
            gate_label.place(relx=0.8, y=0, anchor="n")
            refs["gate_label"] = gate_label
        return refs

    def _update_score_bar(self, refs, score, threshold):
        """Fill the bar to the score, mark the gate, color by gate state."""
        clamped = max(0, min(100, score))
        refs["fill"].place(x=0, y=0, relwidth=clamped / 100.0, relheight=1.0)
        refs["fill"].configure(fg_color=GREEN if score >= threshold else AMBER)
        refs["marker"].place(relx=threshold / 100.0, y=-3, anchor="n")
        if "gate_label" in refs:
            refs["gate_label"].configure(text=f"Gate {threshold}")
            refs["gate_label"].place(relx=threshold / 100.0, y=0, anchor="n")

    def _distance_text(self, score):
        """Distance from the score to the gate, in plain words."""
        diff = score - self.current_threshold
        if diff > 0:
            return f"{diff} over the gate"
        if diff < 0:
            return f"{-diff} short of the gate"
        return "At the gate"

    def _verdict_sentence(self, score, verdict, gate_open):
        """One sentence stating the verdict in plain words, from the prompt
        definitions. No gap or evidence text is paraphrased here; the quoted
        lists below the sentence carry the detail."""
        definition = VERDICT_DEFINITIONS.get(verdict, "")
        if gate_open:
            if definition:
                return f"Gate open: {definition}. The evidence below is why."
            return "Gate open: the score meets the gate. The evidence below is why."
        if verdict == "STRONG":
            return ("Locked: the resume clearly covers the core requirements, "
                    "but the score is below the gate. The evidence and gaps below are why.")
        if definition:
            return f"Locked: {definition}. The gaps below are why."
        return "Locked: the score is below the gate. The gaps below are why."

    def _gate_line_text(self, score, gate_open):
        if gate_open:
            return (f"Gate open: score {score}, meets the {self.current_threshold} "
                    f"gate. The evidence above is why.")
        return (f"Locked: score {score}, needs {self.current_threshold} to tailor. "
                f"The gaps above are why.")

    def _record_analysis(self, job_title, company, score, verdict):
        """Append one gate decision to the session history."""
        self._recent_analyses.append({
            "job_title": job_title,
            "company": company,
            "score": score,
            "verdict": verdict,
            "gate_open": score >= self.current_threshold,
            "timestamp": datetime.now(),
        })

    def _resume_page_count(self, resume_path):
        """Page count of the resume as the PDF export renders it.

        Formats to a throwaway temp file and deletes it. Returns None when
        the resume cannot be formatted, so no count is shown instead of a
        guessed one.
        """
        try:
            handle, tmp_path = tempfile.mkstemp(suffix=".pdf")
            os.close(handle)
            try:
                _, pages = format_resume_file(resume_path, tmp_path, fmt="pdf")
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            return pages
        except Exception:
            return None

    def _build_overview_view(self, view):
        """Overview: the landing view. Stat cards, top matches, pipeline,
        quick actions, recent gate decisions."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=1)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "Overview",
                         "Where things stand, at a glance. Start here, then go to a job.")

        scroller = ctk.CTkScrollableFrame(view, fg_color=PAGE_BG, corner_radius=0,
                                          border_width=0)
        scroller.grid(row=1, column=0, sticky="nsew", padx=8, pady=(8, 8))
        scroller.grid_columnconfigure(0, weight=1)

        stats = ctk.CTkFrame(scroller, fg_color=PAGE_BG, corner_radius=0)
        stats.grid(row=0, column=0, sticky="ew", padx=8)
        stats.grid_columnconfigure(0, weight=1)
        stats.grid_columnconfigure(1, weight=1)
        stats.grid_columnconfigure(2, weight=1)

        resume_card = self._card(stats)
        resume_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self._section_label(resume_card, "ACTIVE RESUME").pack(anchor="w", padx=16, pady=(14, 0))
        self._overview_resume_name = ctk.CTkLabel(resume_card, text="", font=self._font_score,
                                                  text_color=INK, anchor="w")
        self._overview_resume_name.pack(anchor="w", padx=16, pady=(4, 0))
        self._overview_resume_detail = ctk.CTkLabel(resume_card, text="", font=self._font_small,
                                                    text_color=MUTED_TEXT, anchor="w")
        self._overview_resume_detail.pack(anchor="w", padx=16, pady=(2, 14))

        gate_card = self._card(stats)
        gate_card.grid(row=0, column=1, sticky="nsew", padx=6)
        self._section_label(gate_card, "GATE RULE").pack(anchor="w", padx=16, pady=(14, 0))
        self._overview_gate_value = ctk.CTkLabel(gate_card, text="", font=self._font_score,
                                                 text_color=INK, anchor="w")
        self._overview_gate_value.pack(anchor="w", padx=16, pady=(4, 0))
        self._overview_gate_note = ctk.CTkLabel(gate_card, text="", font=self._font_small,
                                                text_color=MUTED_TEXT, anchor="w")
        self._overview_gate_note.pack(anchor="w", padx=16, pady=(2, 14))

        last_card = self._card(stats)
        last_card.grid(row=0, column=2, sticky="nsew", padx=(6, 0))
        self._section_label(last_card, "LAST MATCH").pack(anchor="w", padx=16, pady=(14, 0))
        self._overview_last_value = ctk.CTkLabel(last_card, text="", font=self._font_score,
                                                 text_color=INK, anchor="w")
        self._overview_last_value.pack(anchor="w", padx=16, pady=(4, 0))
        self._overview_last_detail = ctk.CTkLabel(last_card, text="", font=self._font_small,
                                                  text_color=MUTED_TEXT, anchor="w")
        self._overview_last_detail.pack(anchor="w", padx=16, pady=(2, 0))
        self._overview_last_pill = self._pill(last_card, "", "green")
        self._overview_last_pill.pack(anchor="w", padx=16, pady=(6, 14))

        middle = ctk.CTkFrame(scroller, fg_color=PAGE_BG, corner_radius=0)
        middle.grid(row=1, column=0, sticky="ew", padx=8, pady=(12, 0))
        middle.grid_columnconfigure(0, weight=3)
        middle.grid_columnconfigure(1, weight=2)

        matches_card = self._card(middle)
        matches_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ctk.CTkLabel(matches_card, text="Top matches", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(matches_card, text="Highest scores first. The gate decides what can be tailored.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").pack(anchor="w", padx=16)
        self._overview_matches = ctk.CTkFrame(matches_card, fg_color=CARD_BG, corner_radius=0)
        self._overview_matches.pack(fill="x", padx=16, pady=(8, 14))
        self._overview_matches.grid_columnconfigure(0, weight=1)

        pipe_card = self._card(middle)
        pipe_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        ctk.CTkLabel(pipe_card, text="Application pipeline", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(pipe_card, text="This session. Counts reset when the app closes.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").pack(anchor="w", padx=16)
        self._pipeline_rows = {}
        for row, (key, label, color) in enumerate([
                ("analyzed", "Analyzed", BLUE),
                ("passed", "Passed the gate", GREEN),
                ("tailored", "Tailored", BLUE),
                ("refused", "Refused by the gate", AMBER)]):
            frame = ctk.CTkFrame(pipe_card, fg_color=CARD_BG, corner_radius=0)
            frame.pack(fill="x", padx=16, pady=(10, 0))
            frame.grid_columnconfigure(0, weight=0)
            frame.grid_columnconfigure(1, weight=1)
            count = ctk.CTkLabel(frame, text="0", font=self._font_score,
                                 text_color=INK, anchor="w", width=36)
            count.grid(row=0, column=0, rowspan=2, sticky="w")
            ctk.CTkLabel(frame, text=label, font=self._font_button_small,
                         text_color=INK, anchor="w").grid(row=0, column=1, sticky="w")
            track = ctk.CTkFrame(frame, fg_color=TRACK_BG, corner_radius=4, height=8)
            track.grid(row=1, column=1, sticky="ew", pady=(2, 0))
            track.grid_propagate(False)
            fill = ctk.CTkFrame(track, fg_color=color, corner_radius=4)
            fill.place(x=0, y=0, relwidth=0, relheight=1.0)
            self._pipeline_rows[key] = (count, fill)
        ctk.CTkLabel(pipe_card, text="Refusals count here. A refusal is a decision, not a missing record.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=300, justify="left").pack(anchor="w", padx=16, pady=(12, 14))

        bottom = ctk.CTkFrame(scroller, fg_color=PAGE_BG, corner_radius=0)
        bottom.grid(row=2, column=0, sticky="ew", padx=8, pady=(12, 0))
        bottom.grid_columnconfigure(0, weight=1)
        bottom.grid_columnconfigure(1, weight=1)

        actions_card = self._card(bottom)
        actions_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ctk.CTkLabel(actions_card, text="Quick actions", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(actions_card, text="The next step, without hunting through tabs.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").pack(anchor="w", padx=16)
        tiles = ctk.CTkFrame(actions_card, fg_color=CARD_BG, corner_radius=0)
        tiles.pack(fill="x", padx=16, pady=(10, 14))
        tiles.grid_columnconfigure(0, weight=1)
        tiles.grid_columnconfigure(1, weight=1)
        for index, (target, title, desc) in enumerate([
                ("new", "New Application", "Check a new posting against the active resume."),
                ("prompts", "Edit Prompts", "Change a custom template used for tailoring."),
                ("applications", "View Applications", "Saved applications, scores, and exports."),
                ("resumes", "Manage Resumes", "Upload, preview, and set the active resume.")]):
            tile = ctk.CTkFrame(tiles, fg_color=PAGE_BG, corner_radius=10,
                                border_width=1, border_color=CARD_BORDER)
            tile.grid(row=index // 2, column=index % 2, sticky="nsew",
                      padx=4, pady=4)
            ctk.CTkLabel(tile, text=title, font=self._font_button_small,
                         text_color=INK, anchor="w").pack(anchor="w", padx=12, pady=(10, 0))
            ctk.CTkLabel(tile, text=desc, font=self._font_small,
                         text_color=MUTED_TEXT, anchor="w", wraplength=160,
                         justify="left").pack(anchor="w", padx=12, pady=(2, 0))
            self._text_button(tile, "Open",
                              lambda t=target: self._show_view(t)).pack(anchor="w", padx=6, pady=(2, 6))

        recent_card = self._card(bottom)
        recent_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        ctk.CTkLabel(recent_card, text="Recent gate decisions", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(recent_card, text="Latest first. Score, verdict, and gate state together.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").pack(anchor="w", padx=16)
        self._overview_recent = ctk.CTkFrame(recent_card, fg_color=CARD_BG, corner_radius=0)
        self._overview_recent.pack(fill="x", padx=16, pady=(8, 14))
        self._overview_recent.grid_columnconfigure(0, weight=1)

    def _refresh_overview(self):
        """Rebuild the Overview numbers and lists from current state."""
        if not hasattr(self, "_overview_matches"):
            return
        active = None
        try:
            active = self.resume_model.get_active_resume()
        except Exception:
            active = None
        if active:
            self._overview_resume_name.configure(text=active.get("name", ""))
            pages = self._resume_page_count(active.get("file_path", ""))
            if pages:
                noun = "page" if pages == 1 else "pages"
                self._overview_resume_detail.configure(text=f"{pages} {noun}")
            else:
                self._overview_resume_detail.configure(text="Page count unavailable")
        else:
            self._overview_resume_name.configure(text="No active resume")
            self._overview_resume_detail.configure(text="Upload a resume in Resumes.")
        self._overview_gate_value.configure(text=f"{self.current_threshold} to tailor")
        self._overview_gate_note.configure(
            text=f"Below {self.current_threshold}, tailoring stays locked.")
        if self._recent_analyses:
            last = self._recent_analyses[-1]
            self._overview_last_value.configure(
                text=f"{last['score']}, {last['verdict']}")
            self._overview_last_detail.configure(
                text=last["job_title"] if last["job_title"] else "Untitled posting")
            self._overview_last_pill.configure(
                text="GATE OPEN" if last["gate_open"] else "GATE LOCKED",
                fg_color=GREEN_BG if last["gate_open"] else AMBER_BG,
                text_color=GREEN_TEXT if last["gate_open"] else AMBER_TEXT)
            self._overview_last_pill.pack(anchor="w", padx=16, pady=(6, 14))
        else:
            self._overview_last_value.configure(text="Not analyzed")
            self._overview_last_detail.configure(text="Run Analyze Match in New Application.")
            self._overview_last_pill.pack_forget()

        for child in self._overview_matches.winfo_children():
            child.destroy()
        top = sorted(self._recent_analyses, key=lambda a: a["score"], reverse=True)[:3]
        if not top:
            ctk.CTkLabel(self._overview_matches,
                         text="No matches yet this session. Run Analyze Match in New Application.",
                         font=self._font_body, text_color=MUTED_TEXT, anchor="w",
                         wraplength=420, justify="left").grid(row=0, column=0, sticky="w")
        for row, item in enumerate(top):
            frame = ctk.CTkFrame(self._overview_matches, fg_color=CARD_BG, corner_radius=0)
            frame.grid(row=row, column=0, sticky="ew", pady=(6, 0))
            frame.grid_columnconfigure(0, weight=1)
            frame.grid_columnconfigure(1, weight=0)
            left = ctk.CTkFrame(frame, fg_color=CARD_BG, corner_radius=0)
            left.grid(row=0, column=0, sticky="ew", padx=(0, 12))
            title = item["job_title"] if item["job_title"] else "Untitled posting"
            ctk.CTkLabel(left, text=title, font=self._font_button_small,
                         text_color=INK, anchor="w").pack(anchor="w")
            company = item["company"] if item["company"] else "Unknown company"
            ctk.CTkLabel(left, text=company, font=self._font_small,
                         text_color=MUTED_TEXT, anchor="w").pack(anchor="w")
            refs = self._score_bar(left, height=8)
            self._update_score_bar(refs, item["score"], self.current_threshold)
            right = ctk.CTkFrame(frame, fg_color=CARD_BG, corner_radius=0)
            right.grid(row=0, column=1, sticky="ne")
            ctk.CTkLabel(right, text=str(item["score"]), font=self._font_score,
                         text_color=INK, anchor="e").pack(anchor="e")
            pill_kind = "green" if item["verdict"] == "STRONG" else "amber"
            self._pill(right, item["verdict"], pill_kind).pack(anchor="e", pady=(2, 0))
            gate_text = "Gate open" if item["gate_open"] else "Gate locked"
            gate_color = GREEN_TEXT if item["gate_open"] else AMBER_TEXT
            ctk.CTkLabel(right, text=gate_text, font=self._font_small,
                         text_color=gate_color, anchor="e").pack(anchor="e")

        analyzed = len(self._recent_analyses)
        passed = sum(1 for a in self._recent_analyses if a["gate_open"])
        refused = analyzed - passed
        counts = {"analyzed": analyzed, "passed": passed,
                  "tailored": self._session_tailored, "refused": refused}
        peak = max(counts.values()) if counts else 0
        for key, (count_label, fill) in self._pipeline_rows.items():
            count_label.configure(text=str(counts[key]))
            width = (counts[key] / peak) if peak else 0
            fill.place(x=0, y=0, relwidth=width, relheight=1.0)

        for child in self._overview_recent.winfo_children():
            child.destroy()
        recent = list(reversed(self._recent_analyses))[:5]
        if not recent:
            ctk.CTkLabel(self._overview_recent,
                         text="No gate decisions yet this session.",
                         font=self._font_body, text_color=MUTED_TEXT, anchor="w").grid(
                             row=0, column=0, sticky="w")
        for row, item in enumerate(recent):
            frame = ctk.CTkFrame(self._overview_recent, fg_color=CARD_BG, corner_radius=0)
            frame.grid(row=row, column=0, sticky="ew", pady=(6, 0))
            frame.grid_columnconfigure(0, weight=0)
            frame.grid_columnconfigure(1, weight=1)
            frame.grid_columnconfigure(2, weight=0)
            ctk.CTkLabel(frame, text=str(item["score"]), font=self._font_score,
                         text_color=INK, anchor="w", width=44).grid(row=0, column=0, sticky="w")
            middle = ctk.CTkFrame(frame, fg_color=CARD_BG, corner_radius=0)
            middle.grid(row=0, column=1, sticky="ew", padx=(4, 8))
            title = item["job_title"] if item["job_title"] else "Untitled posting"
            ctk.CTkLabel(middle, text=title, font=self._font_button_small,
                         text_color=INK, anchor="w").pack(anchor="w")
            gate = "gate open" if item["gate_open"] else "gate locked"
            ctk.CTkLabel(middle, text=f"Score {item['score']}, {item['verdict']}, {gate}.",
                         font=self._font_small, text_color=MUTED_TEXT, anchor="w").pack(anchor="w")
            pill_kind = "green" if item["verdict"] == "STRONG" else "amber"
            self._pill(frame, item["verdict"], pill_kind).grid(row=0, column=2, sticky="e")

    def _build_new_application_view(self, view):
        """New Application: import and form on the left, result panel on the
        right. The form starts empty; the result panel starts empty until
        Analyze Match runs."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=1)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "New Application",
                         "Check the fit before any tailoring happens.")

        body = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        body.grid(row=1, column=0, sticky="nsew", padx=16, pady=(12, 12))
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        form_card = self._card(body)
        form_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        form_card.grid_columnconfigure(0, weight=1)
        form_card.grid_rowconfigure(0, weight=0)
        form_card.grid_rowconfigure(1, weight=1)
        form_card.grid_rowconfigure(2, weight=0)
        ctk.CTkLabel(form_card, text="Job details", font=self._font_card_title,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w",
                                                      padx=16, pady=(14, 0))
        form_scroll = ctk.CTkScrollableFrame(form_card, fg_color=CARD_BG, corner_radius=0,
                                             border_width=0)
        form_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(4, 0))
        form_scroll.grid_columnconfigure(0, weight=1)
        self._build_import_section(form_scroll)
        self._build_job_form(form_scroll)
        button_row = ctk.CTkFrame(form_card, fg_color=CARD_BG, corner_radius=0)
        button_row.grid(row=2, column=0, sticky="ew", padx=16, pady=(10, 14))
        button_row.grid_columnconfigure(0, weight=1)
        self.analyze_button = self._primary_button(button_row, "Analyze Match",
                                                   self.analyze_match)
        self.analyze_button.grid(row=0, column=0, sticky="ew")
        self.clear_button = self._outline_button(button_row, "Clear Fields",
                                                 self.clear_fields)
        self.clear_button.grid(row=1, column=0, sticky="ew", pady=(8, 0))

        result_card = self._card(body)
        result_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        result_card.grid_columnconfigure(0, weight=1)
        result_card.grid_rowconfigure(0, weight=1)
        result_card.grid_rowconfigure(1, weight=0)
        self._result_container = ctk.CTkScrollableFrame(result_card, fg_color=CARD_BG,
                                                        corner_radius=0, border_width=0)
        self._result_container.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 0))
        self._result_container.grid_columnconfigure(0, weight=1)
        self.tailor_button = self._primary_button(result_card, "Tailor", self.start_tailoring)
        self.tailor_button.grid(row=1, column=0, sticky="ew", padx=16, pady=(10, 14))
        self.tailor_button.configure(state="disabled")
        self._render_result_panel()

    def _build_import_section(self, parent):
        """IMPORT A POSTING: paste a posting, or fetch one from a link.
        One or the other. URL fetch is not built; paste is the fallback."""
        self._section_label(parent, "IMPORT A POSTING").grid(
            row=0, column=0, sticky="w", padx=8, pady=(8, 0))
        ctk.CTkLabel(parent, text="Paste a posting, or fetch one from a link. One or the other.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=1, column=0, sticky="w", padx=8)
        self.import_instructions = ctk.CTkLabel(
            parent, text="Paste job description text below:",
            font=self._font_small, text_color=BODY_TEXT, anchor="w")
        self.import_instructions.grid(row=2, column=0, sticky="w", padx=8, pady=(8, 0))
        self.import_text = ctk.CTkTextbox(parent, height=90, wrap="word",
                                          font=self._font_body, fg_color=CARD_BG,
                                          border_width=1, border_color=ENTRY_BORDER,
                                          corner_radius=8)
        self.import_text.grid(row=3, column=0, sticky="ew", padx=8, pady=(4, 0))
        import_row = ctk.CTkFrame(parent, fg_color=CARD_BG, corner_radius=0)
        import_row.grid(row=4, column=0, sticky="ew", padx=8, pady=(8, 0))
        import_row.grid_columnconfigure(0, weight=1)
        import_row.grid_columnconfigure(1, weight=1)
        import_row.grid_columnconfigure(2, weight=1)
        self.import_source_var = tk.StringVar(value="Plain Text")
        source_menu = ctk.CTkOptionMenu(
            import_row, variable=self.import_source_var,
            values=["Plain Text", "LinkedIn HTML", "Email Content"],
            command=lambda choice: self._update_import_instructions(),
            fg_color=CARD_BG, button_color=CARD_BG, button_hover_color=PAGE_BG,
            text_color=INK, dropdown_fg_color=CARD_BG,
            dropdown_text_color=INK,
            corner_radius=8, height=36, font=self._font_body)
        source_menu.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.parse_button = self._outline_button(import_row, "Import",
                                                 self._parse_and_import_job)
        self.parse_button.grid(row=0, column=1, sticky="ew", padx=4)
        self.clear_import_button = self._outline_button(import_row, "Clear",
                                                        self._clear_import_fields)
        self.clear_import_button.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        divider = ctk.CTkFrame(parent, fg_color=CARD_BG, corner_radius=0)
        divider.grid(row=5, column=0, sticky="ew", padx=8, pady=(12, 4))
        divider.grid_columnconfigure(0, weight=1)
        divider.grid_columnconfigure(1, weight=0)
        divider.grid_columnconfigure(2, weight=1)
        ctk.CTkFrame(divider, fg_color=CARD_BORDER, height=1).grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(divider, text="or", font=self._font_small,
                     text_color=MUTED_TEXT).grid(row=0, column=1, padx=8)
        ctk.CTkFrame(divider, fg_color=CARD_BORDER, height=1).grid(row=0, column=2, sticky="ew")

        ctk.CTkLabel(parent, text="Import from URL", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=6, column=0, sticky="w",
                                                      padx=8, pady=(4, 0))
        url_row = ctk.CTkFrame(parent, fg_color=CARD_BG, corner_radius=0)
        url_row.grid(row=7, column=0, sticky="ew", padx=8, pady=(4, 0))
        url_row.grid_columnconfigure(0, weight=1)
        url_row.grid_columnconfigure(1, weight=0)
        self.job_url_entry = ctk.CTkEntry(url_row, placeholder_text="Paste a job posting link",
                                          font=self._font_body, fg_color=CARD_BG,
                                          border_width=1, border_color=ENTRY_BORDER,
                                          corner_radius=8, height=36)
        self.job_url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        fetch_button = self._outline_button(url_row, "Fetch", self._fetch_from_url)
        fetch_button.grid(row=0, column=1, sticky="ew")
        ctk.CTkLabel(parent, text="If a board blocks fetching, paste the posting above instead.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=8, column=0, sticky="w", padx=8, pady=(4, 0))

    def _build_job_form(self, parent):
        """Job title, company, role level, Custom prompt, description, resume."""
        ctk.CTkLabel(parent, text="Job title", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=9, column=0, sticky="w",
                                                      padx=8, pady=(14, 0))
        self.job_title_entry = ctk.CTkEntry(parent, font=self._font_body, fg_color=CARD_BG,
                                            border_width=1, border_color=ENTRY_BORDER,
                                            corner_radius=8, height=36)
        self.job_title_entry.grid(row=10, column=0, sticky="ew", padx=8, pady=(4, 0))

        company_role = ctk.CTkFrame(parent, fg_color=CARD_BG, corner_radius=0)
        company_role.grid(row=11, column=0, sticky="ew", padx=8, pady=(10, 0))
        company_role.grid_columnconfigure(0, weight=1)
        company_role.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(company_role, text="Company", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(company_role, text="Role level", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.company_entry = ctk.CTkEntry(company_role, font=self._font_body, fg_color=CARD_BG,
                                          border_width=1, border_color=ENTRY_BORDER,
                                          corner_radius=8, height=36)
        self.company_entry.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(4, 0))
        self.role_var = tk.StringVar(value="Standard")
        role_menu = ctk.CTkOptionMenu(
            company_role, variable=self.role_var,
            values=["Standard", "Senior", "Lead", "Principal"],
            fg_color=CARD_BG, button_color=CARD_BG, button_hover_color=PAGE_BG,
            text_color=INK, dropdown_fg_color=CARD_BG,
            dropdown_text_color=INK,
            corner_radius=8, height=36, font=self._font_body)
        role_menu.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(4, 0))
        self._text_button(company_role, "Role levels", self._show_role_help).grid(
            row=2, column=1, sticky="w", padx=(2, 0), pady=(2, 0))

        ctk.CTkLabel(parent, text="Custom prompt", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=12, column=0, sticky="w",
                                                      padx=8, pady=(10, 0))
        self.custom_prompt_var = tk.StringVar(value="None (use role template)")
        self.custom_prompt_combo = ctk.CTkOptionMenu(
            parent, variable=self.custom_prompt_var,
            values=self._list_custom_prompts(),
            fg_color=CARD_BG, button_color=CARD_BG, button_hover_color=PAGE_BG,
            text_color=INK, dropdown_fg_color=CARD_BG,
            dropdown_text_color=INK,
            corner_radius=8, height=36, font=self._font_body)
        self.custom_prompt_combo.grid(row=13, column=0, sticky="ew", padx=8, pady=(4, 0))

        ctk.CTkLabel(parent, text="Job description", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=14, column=0, sticky="w",
                                                      padx=8, pady=(10, 0))
        self.job_desc_text = ctk.CTkTextbox(parent, height=120, wrap="word",
                                            font=self._font_body, fg_color=CARD_BG,
                                            border_width=1, border_color=ENTRY_BORDER,
                                            corner_radius=8)
        self.job_desc_text.grid(row=15, column=0, sticky="ew", padx=8, pady=(4, 0))

        # A match result only describes the job description it was computed from
        self.job_desc_text.bind("<KeyRelease>", lambda e: self._invalidate_match())
        self.job_desc_text.bind("<<Paste>>", lambda e: self._invalidate_match())

        ctk.CTkLabel(parent, text="Resume", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=16, column=0, sticky="w",
                                                      padx=8, pady=(10, 0))
        self._form_resume_entry = ctk.CTkEntry(parent, font=self._font_body, fg_color=PAGE_BG,
                                               border_width=1, border_color=ENTRY_BORDER,
                                               corner_radius=8, height=36, state="disabled")
        self._form_resume_entry.grid(row=17, column=0, sticky="ew", padx=8, pady=(4, 0))
        ctk.CTkLabel(parent, text="The gate uses the active resume. Change it in Resumes.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=18, column=0, sticky="w", padx=8, pady=(4, 8))
        self._refresh_form_resume()

    def _fetch_from_url(self):
        """Fetch is roadmap item 1 and is not built. Say so, do not fake it."""
        self._log_message("URL fetch is not built yet, paste the posting instead.", "info")
        messagebox.showinfo(
            "URL fetch is not built yet",
            "Fetching a posting from a link is not built yet. "
            "Paste the posting text in the box above instead.")

    def _render_result_panel(self):
        """Rebuild the result panel from the stored match, or show the empty
        state when no current match exists. Also sets the Tailor button."""
        for child in self._result_container.winfo_children():
            child.destroy()
        if not self.match_data:
            ctk.CTkLabel(self._result_container, text="No match yet.",
                         font=self._font_card_title, text_color=INK, anchor="w").grid(
                             row=0, column=0, sticky="w", padx=8, pady=(8, 0))
            ctk.CTkLabel(self._result_container,
                         text="Run Analyze Match to see the score, the verdict, and the reasons here.",
                         font=self._font_body, text_color=MUTED_TEXT, anchor="w",
                         wraplength=340, justify="left").grid(row=1, column=0, sticky="w",
                                                               padx=8, pady=(4, 0))
            self.tailor_button.configure(text="Tailor", state="disabled",
                                         fg_color=GRAY_BG, hover_color=GRAY_BG,
                                         text_color=GRAY_TEXT)
            return
        score = self.match_data.get("overall_score", 0)
        verdict = self.match_data.get("verdict", "")
        evidence = self.match_data.get("evidence", []) or []
        gaps = self.match_data.get("gaps", []) or []
        gate_open = score >= self.current_threshold

        header = ctk.CTkFrame(self._result_container, fg_color=CARD_BG, corner_radius=0)
        header.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 0))
        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=0)
        score_frame = ctk.CTkFrame(header, fg_color=CARD_BG, corner_radius=0)
        score_frame.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(score_frame, text=str(score), font=self._font_big_score,
                     text_color=INK).pack(side="left")
        ctk.CTkLabel(score_frame, text="/ 100", font=self._font_body,
                     text_color=MUTED_TEXT).pack(side="left", padx=(6, 0), pady=(14, 0))
        pills = ctk.CTkFrame(header, fg_color=CARD_BG, corner_radius=0)
        pills.grid(row=0, column=1, sticky="ne")
        gate_pill = self._pill(pills, "GATE OPEN" if gate_open else "GATE LOCKED",
                               "green" if gate_open else "amber")
        gate_pill.pack(anchor="e")
        if verdict:
            pill_kind = "green" if verdict == "STRONG" else "amber"
            self._pill(pills, verdict, pill_kind).pack(anchor="e", pady=(4, 0))

        sentence = self._verdict_sentence(score, verdict, gate_open)
        box_bg = GREEN_BOX if gate_open else AMBER_BOX
        accent = GREEN if gate_open else AMBER
        sentence_outer = ctk.CTkFrame(self._result_container, fg_color=box_bg,
                                      corner_radius=8)
        sentence_outer.grid(row=1, column=0, sticky="ew", padx=8, pady=(10, 0))
        sentence_outer.grid_columnconfigure(1, weight=1)
        ctk.CTkFrame(sentence_outer, fg_color=accent, corner_radius=0, width=4, height=10).grid(
            row=0, column=0, sticky="ns")
        ctk.CTkLabel(sentence_outer, text=sentence, font=self._font_button_small,
                     text_color=INK, anchor="w", wraplength=330, justify="left",
                     fg_color="transparent").grid(row=0, column=1, sticky="ew",
                                                  padx=(10, 10), pady=10)

        score_row = ctk.CTkFrame(self._result_container, fg_color=CARD_BG, corner_radius=0)
        score_row.grid(row=2, column=0, sticky="ew", padx=8, pady=(12, 0))
        score_row.grid_columnconfigure(0, weight=1)
        score_row.grid_columnconfigure(1, weight=0)
        ctk.CTkLabel(score_row, text="Score", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w")
        distance = self._distance_text(score)
        ctk.CTkLabel(score_row, text=distance, font=self._font_button_small,
                     text_color=GREEN_TEXT if gate_open else AMBER_TEXT,
                     anchor="e").grid(row=0, column=1, sticky="e")
        bar_holder = ctk.CTkFrame(self._result_container, fg_color=CARD_BG, corner_radius=0)
        bar_holder.grid(row=3, column=0, sticky="ew", padx=8, pady=(4, 0))
        refs = self._score_bar(bar_holder, height=10, show_axis=True)
        self._update_score_bar(refs, score, self.current_threshold)

        ctk.CTkLabel(self._result_container, text=SCORE_DEFINITION_LINE,
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=340, justify="left").grid(row=4, column=0, sticky="w",
                                                          padx=8, pady=(8, 0))
        ctk.CTkLabel(self._result_container, text="Why this score",
                     font=self._font_card_title, text_color=INK, anchor="w").grid(
                         row=5, column=0, sticky="w", padx=8, pady=(12, 0))
        ctk.CTkLabel(self._result_container,
                     text="Gaps are what the job asks for that the resume does not clearly cover. Evidence is what the resume shows.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=340, justify="left").grid(row=6, column=0, sticky="w",
                                                          padx=8)
        why = ctk.CTkFrame(self._result_container, fg_color=CARD_BG, corner_radius=0)
        why.grid(row=7, column=0, sticky="ew", padx=8, pady=(8, 0))
        why.grid_columnconfigure(0, weight=1)
        why.grid_columnconfigure(1, weight=1)
        asks_card = ctk.CTkFrame(why, fg_color=PAGE_BG, corner_radius=10,
                                 border_width=1, border_color=CARD_BORDER)
        asks_card.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        self._section_label(asks_card, "JOB ASKS").pack(anchor="w", padx=10, pady=(8, 0))
        if gaps:
            for gap in gaps:
                ctk.CTkLabel(asks_card, text=f"* {gap}", font=self._font_small,
                             text_color=BODY_TEXT, anchor="w", wraplength=150,
                             justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        else:
            ctk.CTkLabel(asks_card, text="No gaps listed. Nothing missing against the core requirements.",
                         font=self._font_small, text_color=GREEN_TEXT, anchor="w",
                         wraplength=150, justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        ctk.CTkFrame(asks_card, fg_color=PAGE_BG, height=8).pack()
        shows_card = ctk.CTkFrame(why, fg_color=PAGE_BG, corner_radius=10,
                                  border_width=1, border_color=CARD_BORDER)
        shows_card.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        self._section_label(shows_card, "RESUME SHOWS").pack(anchor="w", padx=10, pady=(8, 0))
        if evidence:
            for item in evidence:
                ctk.CTkLabel(shows_card, text=f"* {item}", font=self._font_small,
                             text_color=BODY_TEXT, anchor="w", wraplength=150,
                             justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        else:
            ctk.CTkLabel(shows_card, text="No evidence listed.",
                         font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                         wraplength=150, justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        ctk.CTkFrame(shows_card, fg_color=PAGE_BG, height=8).pack()

        gate_line = ctk.CTkLabel(self._result_container,
                                 text=self._gate_line_text(score, gate_open),
                                 font=self._font_button_small,
                                 text_color=GREEN_TEXT if gate_open else AMBER_TEXT,
                                 anchor="w", wraplength=340, justify="left")
        gate_line.grid(row=8, column=0, sticky="w", padx=8, pady=(12, 8))
        if gate_open:
            self.tailor_button.configure(text="Tailor resume and cover letter",
                                         state="normal",
                                         fg_color=BLUE, hover_color=BLUE_HOVER,
                                         text_color=CARD_BG)
        else:
            self.tailor_button.configure(text="Tailor (locked)", state="disabled",
                                         fg_color=GRAY_BG, hover_color=GRAY_BG,
                                         text_color=GRAY_TEXT)

    def _invalidate_match(self):
        """Clear a match result that no longer describes the current inputs."""
        self.match_data = None
        self._match_job_description = None
        self._match_resume_text = None
        if hasattr(self, "_result_container"):
            self._render_result_panel()
        self._refresh_status_strip()

    def analyze_match(self):
        """Analyze resume-job compatibility and display match score"""
        self._log_message("Starting match analysis...", "info")

        # Get active resume
        resume_text = self._load_selected_resume()
        if not resume_text:
            messagebox.showerror("Error", "No active resume loaded. Please upload and set a resume as Active first.")
            self._log_message("Match analysis failed: No active resume", "error")
            return

        # Get job description (ONLY requirement for match analysis - Golden Rule #1)
        job_description = self.job_desc_text.get('1.0', tk.END).strip()
        if not job_description or len(job_description) < 100:
            messagebox.showerror("Error", "Please enter a detailed job description (minimum 100 characters).")
            self._log_message("Match analysis failed: Job description too short", "error")
            return

        # Golden Rule #1: Job title and company are NOT required for compatibility checking

        try:
            # Call AI match analyzer. AI scores may vary slightly between
            # runs due to the non-deterministic nature of language models.
            # Show visual feedback that analysis is in progress.
            self.analyze_button.configure(text="Analyzing...", state='disabled')
            self.master.update_idletasks()

            self.match_data = analyze_match(resume_text, job_description)
            self._match_job_description = job_description
            self._match_resume_text = resume_text
            score = self.match_data.get('overall_score', 0)
            verdict = self.match_data.get('verdict', '')

            # Restore button and show results in the result panel
            self.analyze_button.configure(text="Analyze Match", state='normal')

            # Color coding based on score vs threshold
            if score >= self.current_threshold:
                self._log_message(f"Match analysis complete: {score}% {verdict} (threshold met)", "info")
            else:
                self._log_message(f"Match analysis complete: {score}% {verdict} (below threshold)", "warning")

            self._record_analysis(self.job_title_entry.get().strip(),
                                  self.company_entry.get().strip(),
                                  score, verdict)
            self._render_result_panel()
            self._refresh_status_strip()

        except Exception as e:
            self._invalidate_match()
            self._log_message(f"Match analysis error: {e}", "error")
            messagebox.showerror("Error", f"Match analysis failed: {e}")
            self.analyze_button.configure(text="Analyze Match", state='normal')

    def _match_is_current(self):
        """True only if the stored match still describes the current inputs."""
        if not self.match_data:
            return False
        if self.match_data.get('overall_score', 0) < self.current_threshold:
            return False
        if self._match_job_description is None or self._match_resume_text is None:
            return False
        if self.job_desc_text.get('1.0', tk.END).strip() != self._match_job_description:
            return False
        if self._load_selected_resume() != self._match_resume_text:
            return False
        return True
    def _list_custom_prompts(self):
        """List saved custom prompt templates, with the default choice first."""
        choices = ["None (use role template)"]
        prompts_dir = Path("prompts/user")
        if prompts_dir.exists():
            choices.extend(sorted(f.name for f in prompts_dir.glob("*.txt.j2")))
        return choices

    def _refresh_custom_prompt_choices(self):
        """Refresh the Custom Prompt dropdown from prompts/user/."""
        if not hasattr(self, 'custom_prompt_combo') or not self.custom_prompt_combo:
            return
        current = self.custom_prompt_var.get()
        choices = self._list_custom_prompts()
        self.custom_prompt_combo.configure(values=choices)
        if current not in choices:
            self.custom_prompt_var.set(choices[0])

    def start_tailoring(self):
        """Validate all prerequisites and start AI-powered tailoring"""
        if self._pending_review is not None:
            messagebox.showwarning("Review in progress", "Finish the review in progress before starting another tailoring run.")
            return
        self._log_message("Validating tailoring prerequisites...", "info")
        
        # Get job description first
        job_description = self.job_desc_text.get('1.0', tk.END).strip()
        if not job_description or len(job_description) < 100:
            messagebox.showerror("Insufficient Job Description", "Please enter a detailed job description (minimum 100 characters).")
            return
        
        # Prerequisites: job title, company, description, match score >= threshold
        job_title = self.job_title_entry.get().strip()
        company = self.company_entry.get().strip()
        
        # If job title or company are missing, try to extract them using AI.
        # Extracted values are not trusted silently. Each must appear
        # verbatim in the posting and be confirmed by the user.
        title_was_blank = not job_title
        company_was_blank = not company
        candidates = {}
        if title_was_blank or company_was_blank:
            self._log_message("Attempting to auto-extract job title and company...", "info")
            try:
                extracted_details = extract_job_details(job_description)
            except Exception as e:
                self._log_message(f"Failed to auto-extract job details: {e}", "warning")
                extracted_details = {}
            if title_was_blank and extracted_details.get('job_title') and extracted_details['job_title'] != 'Unknown':
                if verify_verbatim(extracted_details['job_title'], job_description):
                    candidates['job_title'] = extracted_details['job_title']
                else:
                    self._log_message("Extracted job title not found word for word in the posting, discarding it.", "warning")
            if company_was_blank and extracted_details.get('company_name') and extracted_details['company_name'] != 'Unknown':
                if verify_verbatim(extracted_details['company_name'], job_description):
                    candidates['company'] = extracted_details['company_name']
                else:
                    self._log_message("Extracted company not found word for word in the posting, discarding it.", "warning")
        if candidates:
            confirmed = self._show_extraction_confirm(candidates, job_description)
            if confirmed is None:
                self._log_message("Tailoring cancelled at name confirmation.", "info")
                return
            if 'job_title' in candidates:
                job_title = apply_confirmation(candidates['job_title'], job_description, confirmed.get('job_title', False))
                if job_title:
                    self.job_title_entry.delete(0, tk.END)
                    self.job_title_entry.insert(0, job_title)
                    self._log_message(f"Confirmed job title: {job_title}", "info")
            if 'company' in candidates:
                company = apply_confirmation(candidates['company'], job_description, confirmed.get('company', False))
                if company:
                    self.company_entry.delete(0, tk.END)
                    self.company_entry.insert(0, company)
                    self._log_message(f"Confirmed company: {company}", "info")
        
        # Load resume
        resume_text = self._load_selected_resume()
        if not resume_text:
            messagebox.showerror("Missing Active Resume", "No active resume found. Please upload and set a resume as Active.")
            return
        
        # Check match data exists and meets threshold
        if not hasattr(self, 'match_data') or not self.match_data:
            messagebox.showerror("No Match Analysis", "Please click 'Analyze Match' first to check compatibility.")
            return
        
        score = self.match_data.get('overall_score', 0)
        if score < self.current_threshold:
            messagebox.showerror("Match Too Low", f"Match score {score}% is below minimum threshold of {self.current_threshold}%. Consider improving your resume or applying to a different role.")
            self._log_message(f"Tailoring blocked: match {score}% < threshold {self.current_threshold}%", "warning")
            return
        
        # All validations passed - proceed with AI tailoring
        self.set_ui_enabled(False)
        self._processing = True  # Track processing state
        self._log_message("Starting AI-powered tailoring...", "info")
        
        # Get role level
        role_level = self.role_var.get()
        
        # Get selected custom prompt, if any
        selected_prompt = self.custom_prompt_var.get()
        custom_prompt = None if selected_prompt == "None (use role template)" else selected_prompt
        
        # Split prompt values from filing values. Prompt values go to
        # the model, filing values name the saved files and record.
        details = resolve_job_details(job_title, company)
        prompt_title = details["prompt_title"]
        prompt_company = details["prompt_company"]

        # Start tailoring thread with AI engine
        thread = threading.Thread(
            target=self.tailor_application_thread,
            args=(prompt_title, prompt_company, job_description, self.job_url_entry.get(), resume_text, role_level, custom_prompt, details["filing_title"], details["filing_company"])
        )
        thread.daemon = True
        thread.start()
    def tailor_application_thread(self, job_title, company, job_description, job_url, resume_text, role_level, custom_prompt, filing_title, filing_company):
        """Thread function for tailoring process"""
        try:
            # Process and tailor
            result = process_and_tailor_from_gui(
                resume_text, job_description,
                role_level, custom_prompt, job_title, company
            )
            
            # Check for required fields
            if not result or not result.get("resume_text") or not result.get("cover_letter"):
                raise Exception("AI returned incomplete or empty tailoring results")
            
            # FIXED: Use "info" instead of "success" for logging
            self._log_message("Resume tailoring completed successfully", "info")
            
            # Add to queue for main thread
            self.tailoring_queue.put({
                'status': 'success',
                'result': result,
                'job_title': job_title,
                'company': company,
                'filing_title': filing_title,
                'filing_company': filing_company,
                'job_description': job_description,
                'source_resume_text': resume_text
            })
            
        except Exception as e:
            self._log_message(f"Error during tailoring: {e}", "error")
            self.tailoring_queue.put({
                'status': 'error',
                'error': str(e)
            })

    def on_tailoring_complete(self, result_data):
        """Handle completion of tailoring process. Opens the review screen;
        nothing saves until the user chooses Save there."""
        # Reset processing flag
        self._processing = False

        if result_data['status'] == 'error':
            messagebox.showerror("Error", f"Tailoring failed: {result_data['error']}")
            self.set_ui_enabled(True)
            return

        try:
            result = result_data['result']
            prompt_title = result_data['job_title']
            prompt_company = result_data['company']
            filing_title = result_data['filing_title']
            filing_company = result_data['filing_company']
            job_description = result_data.get('job_description', '')

            # Get match score if available
            match_score = 0
            if hasattr(self, 'match_data') and self.match_data:
                match_score = self.match_data.get('overall_score', 0)

            # Grounding review. No silent save when flags exist, and no
            # save at all before the user reviews, clean run or not.
            flags = list(result.get("grounding_flags", []) or [])
            self._pending_review = {
                "result": result,
                "flags": flags,
                "rounds": 0,
                "decision": "accepted",
                "prompt_title": prompt_title,
                "prompt_company": prompt_company,
                "filing_title": filing_title,
                "filing_company": filing_company,
                "job_description": job_description,
                "source_resume_text": result_data.get("source_resume_text", ""),
                "match_score": match_score,
                "match_snapshot": dict(self.match_data) if self.match_data else None,
            }
            self._review_style = resolve_style(None)
            self._logged_highlight_misses = set()
        except Exception as e:
            messagebox.showerror("Save Error", f"Error preparing review: {e}")
            self._log_message(f"Review error: {e}", "error")
            self.set_ui_enabled(True)
            return
        self.set_ui_enabled(True)
        self._render_review()
        self._show_view("review")

    def _build_review_view(self, view):
        """Review before saving: a step inside New Application, not a nav
        view. Preview the tailored output against the job, then decide."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=0)
        view.grid_rowconfigure(2, weight=0)
        view.grid_rowconfigure(3, weight=1)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "Review before saving",
                         "Read what the AI wrote. Nothing is saved until you choose Save.")

        crumb_row = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        crumb_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(8, 0))
        crumb_row.grid_columnconfigure(0, weight=1)
        crumb_row.grid_columnconfigure(1, weight=0)
        ctk.CTkLabel(crumb_row, text="New Application  >  Analyze Match  >  Tailor  >  Review",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=0, column=0, sticky="w")
        self._text_button(crumb_row, "< Back to job", self._review_back_to_job).grid(
            row=0, column=1, sticky="e")

        summary = self._card(view)
        summary.grid(row=2, column=0, sticky="ew", padx=16, pady=(8, 0))
        summary.grid_columnconfigure(0, weight=1)
        summary.grid_columnconfigure(1, weight=0)
        summary.grid_columnconfigure(2, weight=1)
        summary.grid_columnconfigure(3, weight=0)
        summary.grid_columnconfigure(4, weight=1)
        self._review_job_value = self._strip_item(summary, "JOB", 0)
        self._strip_divider(summary, 1)
        self._review_score_value = self._strip_item(summary, "SCORE AND GATE", 2)
        self._strip_divider(summary, 3)
        self._review_grounding_value = self._strip_item(summary, "GROUNDING CHECK", 4)

        body = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        body.grid(row=3, column=0, sticky="nsew", padx=16, pady=(12, 12))
        body.grid_columnconfigure(0, weight=3)
        body.grid_columnconfigure(1, weight=2)
        body.grid_rowconfigure(0, weight=1)

        left_card = self._card(body)
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left_card.grid_columnconfigure(0, weight=1)
        left_card.grid_rowconfigure(0, weight=1)
        left_card.grid_rowconfigure(1, weight=0)
        self._review_tabs = ctk.CTkTabview(left_card, fg_color=CARD_BG,
                                           segmented_button_fg_color=PAGE_BG,
                                           segmented_button_selected_color=ROW_SELECTED_BG,
                                           segmented_button_selected_hover_color=ROW_SELECTED_BG,
                                           segmented_button_unselected_color=PAGE_BG,
                                           text_color=INK)
        self._review_tabs.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 0))
        self._review_tabs.add("Tailored documents")
        self._review_tabs.add("Job description")
        self._review_tabs.add("Source resume")
        docs_tab = self._review_tabs.tab("Tailored documents")
        docs_tab.grid_columnconfigure(0, weight=1)
        docs_tab.grid_rowconfigure(1, weight=1)
        docs_tab.grid_rowconfigure(3, weight=1)
        ctk.CTkLabel(docs_tab, text="Tailored resume", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w", pady=(4, 0))
        self._review_resume_box = ctk.CTkTextbox(docs_tab, wrap="word", font=self._font_mono_small,
                                                 fg_color=CARD_BG, border_width=1,
                                                 border_color=ENTRY_BORDER, corner_radius=8)
        self._review_resume_box.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        ctk.CTkLabel(docs_tab, text="Cover letter", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self._review_cover_box = ctk.CTkTextbox(docs_tab, wrap="word", font=self._font_mono_small,
                                                fg_color=CARD_BG, border_width=1,
                                                border_color=ENTRY_BORDER, corner_radius=8)
        self._review_cover_box.grid(row=3, column=0, sticky="nsew", pady=(4, 0))
        jd_tab = self._review_tabs.tab("Job description")
        jd_tab.grid_columnconfigure(0, weight=1)
        jd_tab.grid_rowconfigure(0, weight=1)
        self._review_jd_box = ctk.CTkTextbox(jd_tab, wrap="word", font=self._font_body,
                                             fg_color=CARD_BG, border_width=1,
                                             border_color=ENTRY_BORDER, corner_radius=8)
        self._review_jd_box.grid(row=0, column=0, sticky="nsew", pady=(4, 0))
        src_tab = self._review_tabs.tab("Source resume")
        src_tab.grid_columnconfigure(0, weight=1)
        src_tab.grid_rowconfigure(0, weight=1)
        self._review_source_box = ctk.CTkTextbox(src_tab, wrap="word", font=self._font_body,
                                                 fg_color=CARD_BG, border_width=1,
                                                 border_color=ENTRY_BORDER, corner_radius=8)
        self._review_source_box.grid(row=0, column=0, sticky="nsew", pady=(4, 0))
        ctk.CTkLabel(left_card, text="Saving writes 3 text files and adds the application to Applications.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=1, column=0, sticky="w", padx=16, pady=(8, 12))

        right_card = self._card(body)
        right_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(0, weight=0)
        right_card.grid_rowconfigure(1, weight=1)
        right_card.grid_rowconfigure(2, weight=0)
        head = ctk.CTkFrame(right_card, fg_color=CARD_BG, corner_radius=0)
        head.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 0))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="Before you save", font=self._font_card_title,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w")
        score_head = ctk.CTkFrame(head, fg_color=CARD_BG, corner_radius=0)
        score_head.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        self._review_score_label = ctk.CTkLabel(score_head, text="", font=self._font_score,
                                                text_color=INK, anchor="w")
        self._review_score_label.pack(side="left")
        self._review_pills = ctk.CTkFrame(score_head, fg_color=CARD_BG, corner_radius=0)
        self._review_pills.pack(side="left", padx=(8, 0))
        bar_holder = ctk.CTkFrame(head, fg_color=CARD_BG, corner_radius=0)
        bar_holder.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self._review_bar_refs = self._score_bar(bar_holder, height=10, show_axis=True)
        self._review_distance_label = ctk.CTkLabel(head, text="", font=self._font_small,
                                                   text_color=MUTED_TEXT, anchor="w")
        self._review_distance_label.grid(row=3, column=0, sticky="w", pady=(2, 0))
        self._review_count_resume = ctk.CTkLabel(head, text="", font=self._font_small,
                                                 text_color=MUTED_TEXT, anchor="w")
        self._review_count_resume.grid(row=4, column=0, sticky="w", pady=(2, 0))
        self._review_count_cover = ctk.CTkLabel(head, text="", font=self._font_small,
                                                text_color=MUTED_TEXT, anchor="w")
        self._review_count_cover.grid(row=5, column=0, sticky="w", pady=(2, 0))

        self._review_middle = ctk.CTkScrollableFrame(right_card, fg_color=CARD_BG,
                                                     corner_radius=0, border_width=0)
        self._review_middle.grid(row=1, column=0, sticky="nsew", padx=8, pady=(8, 0))
        self._review_middle.grid_columnconfigure(0, weight=1)

        bottom = ctk.CTkFrame(right_card, fg_color=CARD_BG, corner_radius=0)
        bottom.grid(row=2, column=0, sticky="ew", padx=16, pady=(8, 14))
        bottom.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(bottom, text="Edit re-runs the grounding check before saving. Up to 5 rounds.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=330, justify="left").grid(row=0, column=0, sticky="w", pady=(0, 8))
        self._review_button_1 = self._primary_button(bottom, "", lambda: None)
        self._review_button_1.grid(row=1, column=0, sticky="ew")
        self._review_button_2 = self._outline_button(bottom, "", lambda: None)
        self._review_button_2.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self._review_button_3 = self._gray_button(bottom, "", lambda: None)
        self._review_button_3.grid(row=3, column=0, sticky="ew", pady=(8, 0))

    def _render_review(self):
        """Fill the review screen from the pending review state."""
        pending = self._pending_review
        if pending is None:
            return
        flags = pending["flags"]
        score = pending["match_score"]
        snapshot = pending["match_snapshot"] or {}
        verdict = snapshot.get("verdict", "")
        evidence = snapshot.get("evidence", []) or []
        gaps = snapshot.get("gaps", []) or []
        gate_open = score >= self.current_threshold

        filing_title = pending["filing_title"]
        filing_company = pending["filing_company"]
        if pending["prompt_company"]:
            job_line = f"{filing_title} at {filing_company}"
        else:
            job_line = filing_title
        self._review_job_value.configure(text=job_line)
        gate = "gate open" if gate_open else "gate locked"
        self._review_score_value.configure(text=f"Score {score}, {verdict}, {gate}")
        if flags:
            noun = "flag" if len(flags) == 1 else "flags"
            self._review_grounding_value.configure(text=f"{len(flags)} {noun} to review",
                                                   text_color=AMBER_TEXT)
        else:
            self._review_grounding_value.configure(text="0 flags, clean",
                                                   text_color=GREEN_TEXT)

        self._fill_review_box(self._review_jd_box, pending["job_description"])
        self._fill_review_box(self._review_source_box, pending["source_resume_text"])
        self._refresh_review_preview()
        self._review_tabs.set("Tailored documents")

        self._review_score_label.configure(text=f"{score} / 100")
        for child in self._review_pills.winfo_children():
            child.destroy()
        gate_pill = self._pill(self._review_pills, "GATE OPEN" if gate_open else "GATE LOCKED",
                               "green" if gate_open else "amber")
        gate_pill.pack(side="left", padx=(0, 4))
        if verdict:
            pill_kind = "green" if verdict == "STRONG" else "amber"
            self._pill(self._review_pills, verdict, pill_kind).pack(side="left")
        self._update_score_bar(self._review_bar_refs, score, self.current_threshold)
        distance = self._distance_text(score)
        self._review_distance_label.configure(
            text=distance,
            text_color=GREEN_TEXT if gate_open else AMBER_TEXT)

        for child in self._review_middle.winfo_children():
            child.destroy()
        row = 0
        row = self._build_review_style_card(row)
        if not pending["prompt_title"] or not pending["prompt_company"]:
            unknowns = []
            if not pending["prompt_title"]:
                unknowns.append("job title")
            if not pending["prompt_company"]:
                unknowns.append("company name")
            if len(unknowns) == 2:
                unknown_line = ("The job title and company name were unknown, "
                                "so the cover letter was written without naming them.")
            else:
                unknown_line = (f"The {unknowns[0]} was unknown, "
                                f"so the cover letter was written without naming it.")
            filing_card = ctk.CTkFrame(self._review_middle, fg_color=PAGE_BG, corner_radius=10,
                                       border_width=1, border_color=CARD_BORDER)
            filing_card.grid(row=row, column=0, sticky="ew", padx=8, pady=(4, 0))
            row += 1
            ctk.CTkLabel(filing_card, text=f"Filing label: {filing_title} at {filing_company}.",
                         font=self._font_button_small, text_color=INK, anchor="w",
                         wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(8, 0))
            ctk.CTkLabel(filing_card, text=unknown_line,
                         font=self._font_small, text_color=BODY_TEXT, anchor="w",
                         wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(2, 8))


        if flags:
            noun = "flag" if len(flags) == 1 else "flags"
            box_text = (f"Grounding check: {len(flags)} {noun}. These are warnings, "
                        f"not proof of an error. Read each flag, then decide.")
            box_bg = AMBER_BG
        else:
            box_text = ("Grounding check: clean. Nothing in the output names an employer, "
                        "date, number, or skill missing from your source resume. "
                        "You still review before saving.")
            box_bg = GREEN_BG
        box = ctk.CTkFrame(self._review_middle, fg_color=box_bg, corner_radius=10)
        box.grid(row=row, column=0, sticky="ew", padx=8, pady=(10, 0))
        row += 1
        ctk.CTkLabel(box, text=box_text, font=self._font_small, text_color=INK,
                     anchor="w", wraplength=280, justify="left").pack(anchor="w",
                                                                      padx=10, pady=10)
        for index, flag in enumerate(flags, start=1):
            card = ctk.CTkFrame(self._review_middle, fg_color=AMBER_BOX, corner_radius=10,
                                border_width=1, border_color=AMBER_BG)
            card.grid(row=row, column=0, sticky="ew", padx=8, pady=(8, 0))
            row += 1
            where = flag.get("where", "")
            where_label = "COVER LETTER" if where == "cover_letter" else "RESUME"
            ctk.CTkLabel(card, text=f"FLAG {index}: {flag.get('kind', 'unknown').upper()} IN {where_label}",
                         font=self._font_section, text_color=AMBER_TEXT, anchor="w",
                         wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(8, 0))
            ctk.CTkLabel(card, text=flag.get("value", ""), font=self._font_button_small,
                         text_color=INK, anchor="w", wraplength=280,
                         justify="left").pack(anchor="w", padx=10, pady=(2, 0))
            if flag.get("line"):
                ctk.CTkLabel(card, text=f"Line: {flag.get('line')}",
                             font=self._font_small, text_color=BODY_TEXT, anchor="w",
                             wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(2, 0))
            if flag.get("source_note"):
                ctk.CTkLabel(card, text=f"Source: {flag.get('source_note')}",
                             font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                             wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(2, 8))
            else:
                ctk.CTkFrame(card, fg_color=AMBER_BOX, height=8).pack()

        ctk.CTkLabel(self._review_middle, text="What this job asks",
                     font=self._font_button_small, text_color=INK, anchor="w").grid(
                         row=row, column=0, sticky="w", padx=8, pady=(10, 0))
        row += 1
        asks_card = ctk.CTkFrame(self._review_middle, fg_color=PAGE_BG, corner_radius=10,
                                 border_width=1, border_color=CARD_BORDER)
        asks_card.grid(row=row, column=0, sticky="ew", padx=8, pady=(4, 0))
        row += 1
        self._section_label(asks_card, "JOB ASKS").pack(anchor="w", padx=10, pady=(8, 0))
        if gaps:
            for gap in gaps:
                ctk.CTkLabel(asks_card, text=f"* {gap}", font=self._font_small,
                             text_color=BODY_TEXT, anchor="w", wraplength=280,
                             justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        else:
            ctk.CTkLabel(asks_card, text="No gaps listed.",
                         font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                         wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        ctk.CTkFrame(asks_card, fg_color=PAGE_BG, height=8).pack()
        shows_card = ctk.CTkFrame(self._review_middle, fg_color=PAGE_BG, corner_radius=10,
                                  border_width=1, border_color=CARD_BORDER)
        shows_card.grid(row=row, column=0, sticky="ew", padx=8, pady=(8, 0))
        row += 1
        self._section_label(shows_card, "RESUME SHOWS").pack(anchor="w", padx=10, pady=(8, 0))
        if evidence:
            for item in evidence:
                ctk.CTkLabel(shows_card, text=f"* {item}", font=self._font_small,
                             text_color=BODY_TEXT, anchor="w", wraplength=280,
                             justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        else:
            ctk.CTkLabel(shows_card, text="No evidence listed.",
                         font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                         wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(4, 0))
        ctk.CTkFrame(shows_card, fg_color=PAGE_BG, height=8).pack()

        if flags:
            self._style_review_button(self._review_button_1, "Edit before saving",
                                      "primary", self._review_edit)
            self._style_review_button(self._review_button_2, "Save as is, I accept these flags",
                                      "amber", self._review_save_as_is)
            self._style_review_button(self._review_button_3, "Cancel, save nothing",
                                      "gray", self._review_abandon)
        else:
            self._style_review_button(self._review_button_1, "Save documents",
                                      "primary", self._review_save)
            self._style_review_button(self._review_button_2, "Edit before saving",
                                      "outline", self._review_edit)
            self._style_review_button(self._review_button_3, "Discard, save nothing",
                                      "gray", self._review_abandon)

    def _build_review_style_card(self, row):
        """Style knobs for the open review: font, seven independent
        sizes, header alignment, spacing, and a sizes reset. Choices
        apply to this application only and save with the record."""
        style = self._review_style or resolve_style(None)
        card = ctk.CTkFrame(self._review_middle, fg_color=PAGE_BG, corner_radius=10,
                            border_width=1, border_color=CARD_BORDER)
        card.grid(row=row, column=0, sticky="ew", padx=8, pady=(4, 0))
        card.grid_columnconfigure(0, weight=1)
        self._section_label(card, "STYLE").pack(anchor="w", padx=10, pady=(8, 0))
        ctk.CTkLabel(card, text="Look only. The saved text never changes.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=280, justify="left").pack(anchor="w", padx=10, pady=(2, 0))

        font_row = ctk.CTkFrame(card, fg_color=PAGE_BG, corner_radius=0)
        font_row.pack(anchor="w", padx=10, pady=(8, 0), fill="x")
        ctk.CTkLabel(font_row, text="Font", font=self._font_body,
                     text_color=BODY_TEXT, anchor="w", width=80).pack(side="left")
        font_menu = ctk.CTkOptionMenu(
            font_row, values=list(STYLE_FONTS), command=self._on_review_font_change,
            fg_color=CARD_BG, button_color=CARD_BG, button_hover_color=PAGE_BG,
            text_color=INK, dropdown_fg_color=CARD_BG, dropdown_text_color=INK,
            corner_radius=8, height=30, font=self._font_body, width=130)
        font_menu.pack(side="left", padx=(4, 0))
        font_menu.set(style["font"])

        self._review_size_vars = {}
        for element, label in SIZE_LABELS:
            size_row = ctk.CTkFrame(card, fg_color=PAGE_BG, corner_radius=0)
            size_row.pack(anchor="w", padx=10, pady=(4, 0), fill="x")
            ctk.CTkLabel(size_row, text=label, font=self._font_body,
                         text_color=BODY_TEXT, anchor="w", width=80).pack(side="left")
            minus = ctk.CTkButton(size_row, text="-", width=28, height=28,
                                  font=self._font_body, fg_color=CARD_BG,
                                  hover_color=PAGE_BG, text_color=INK,
                                  border_width=1, border_color=ENTRY_BORDER,
                                  command=lambda e=element: self._on_review_size_step(e, -SIZE_STEP))
            minus.pack(side="left", padx=(4, 0))
            var = tk.StringVar(value=_size_text(style["sizes"][element]))
            self._review_size_vars[element] = var
            entry = ctk.CTkEntry(size_row, textvariable=var, width=52, height=28,
                                 font=self._font_body, fg_color=CARD_BG,
                                 border_color=ENTRY_BORDER, justify="center")
            entry.pack(side="left", padx=(4, 0))
            entry.bind("<Return>", lambda event, e=element, v=var: self._on_review_size_commit(e, v))
            entry.bind("<FocusOut>", lambda event, e=element, v=var: self._on_review_size_commit(e, v))
            plus = ctk.CTkButton(size_row, text="+", width=28, height=28,
                                 font=self._font_body, fg_color=CARD_BG,
                                 hover_color=PAGE_BG, text_color=INK,
                                 border_width=1, border_color=ENTRY_BORDER,
                                 command=lambda e=element: self._on_review_size_step(e, SIZE_STEP))
            plus.pack(side="left", padx=(4, 0))

        align_row = ctk.CTkFrame(card, fg_color=PAGE_BG, corner_radius=0)
        align_row.pack(anchor="w", padx=10, pady=(8, 0), fill="x")
        ctk.CTkLabel(align_row, text="Header", font=self._font_body,
                     text_color=BODY_TEXT, anchor="w", width=80).pack(side="left")
        align_seg = ctk.CTkSegmentedButton(
            align_row, values=["Centered", "Left"],
            command=self._on_review_align_change,
            fg_color=CARD_BG, selected_color=ROW_SELECTED_BG,
            selected_hover_color=ROW_SELECTED_BG, unselected_color=CARD_BG,
            unselected_hover_color=PAGE_BG, text_color=INK, font=self._font_body,
            height=30)
        align_seg.pack(side="left", padx=(4, 0))
        align_seg.set("Centered" if style["name_align"] == "center" else "Left")

        spacing_row = ctk.CTkFrame(card, fg_color=PAGE_BG, corner_radius=0)
        spacing_row.pack(anchor="w", padx=10, pady=(4, 0), fill="x")
        ctk.CTkLabel(spacing_row, text="Spacing", font=self._font_body,
                     text_color=BODY_TEXT, anchor="w", width=80).pack(side="left")
        spacing_seg = ctk.CTkSegmentedButton(
            spacing_row, values=["Standard", "Compact"],
            command=self._on_review_spacing_change,
            fg_color=CARD_BG, selected_color=ROW_SELECTED_BG,
            selected_hover_color=ROW_SELECTED_BG, unselected_color=CARD_BG,
            unselected_hover_color=PAGE_BG, text_color=INK, font=self._font_body,
            height=30)
        spacing_seg.pack(side="left", padx=(4, 0))
        spacing_seg.set("Standard" if style["spacing"] == "standard" else "Compact")

        self._outline_button(card, "Reset sizes", self._on_review_reset_sizes).pack(
            anchor="w", padx=10, pady=(8, 10))
        return row + 1

    def _on_review_font_change(self, value):
        """Font knob: re-render the preview with the new family."""
        if self._review_style is None:
            return
        self._review_style["font"] = value
        self._refresh_review_preview()

    def _on_review_size_step(self, element, delta):
        """Step one size by 0.5 points, clamped to its range. Only that
        element moves; the rest of the style is untouched."""
        if self._review_style is None:
            return
        low, high = SIZE_RANGES[element]
        current = self._review_style["sizes"][element]
        stepped = round((current + delta) * 2) / 2
        new_value = min(high, max(low, stepped))
        self._review_style["sizes"][element] = new_value
        var = self._review_size_vars.get(element)
        if var is not None:
            var.set(_size_text(new_value))
        self._refresh_review_preview()

    def _on_review_size_commit(self, element, var):
        """A typed size: parse, snap to 0.5, clamp to range. An
        unparseable entry reverts to the current value."""
        if self._review_style is None:
            return
        low, high = SIZE_RANGES[element]
        try:
            typed = float(var.get().strip())
        except (TypeError, ValueError):
            var.set(_size_text(self._review_style["sizes"][element]))
            return
        snapped = round(typed * 2) / 2
        new_value = min(high, max(low, snapped))
        self._review_style["sizes"][element] = new_value
        var.set(_size_text(new_value))
        self._refresh_review_preview()

    def _on_review_align_change(self, value):
        """Header alignment knob: the header block moves as one unit."""
        if self._review_style is None:
            return
        self._review_style["name_align"] = "center" if value == "Centered" else "left"
        self._refresh_review_preview()

    def _on_review_spacing_change(self, value):
        """Spacing knob: standard or compact, preview re-renders."""
        if self._review_style is None:
            return
        self._review_style["spacing"] = "standard" if value == "Standard" else "compact"
        self._refresh_review_preview()

    def _on_review_reset_sizes(self):
        """Restore all seven sizes to the measured values in one tap.
        Font, alignment, and spacing are untouched."""
        if self._review_style is None:
            return
        self._review_style["sizes"] = dict(DEFAULT_STYLE["sizes"])
        for element, var in self._review_size_vars.items():
            var.set(_size_text(self._review_style["sizes"][element]))
        self._refresh_review_preview()

    def _refresh_review_preview(self):
        """Re-render the formatted previews, highlights, and counts from
        the pending result and the current review style. Does not
        rebuild the style controls, so knobs keep working while
        adjusting."""
        pending = self._pending_review
        if pending is None:
            return
        if self._review_style is None:
            self._review_style = resolve_style(None)
        result = pending["result"]
        style = self._review_style
        self._render_formatted_resume(self._review_resume_box,
                                      result.get("resume_text", ""), style)
        self._render_formatted_cover(self._review_cover_box,
                                     result.get("cover_letter", ""), style)
        flags = pending["flags"]
        self._highlight_flags(self._review_resume_box,
                              [f for f in flags if f.get("where") == "resume"])
        self._highlight_flags(self._review_cover_box,
                              [f for f in flags if f.get("where") == "cover_letter"])
        self._update_review_counts()

    def _update_review_counts(self):
        """Separate PDF page counts below the score bar. Over-limit
        lines warn in plain words; counts never block saving."""
        pending = self._pending_review
        if pending is None:
            self._review_count_resume.configure(text="")
            self._review_count_cover.configure(text="")
            return
        result = pending["result"]
        try:
            resume_pages, cover_pages = separate_page_counts(
                result.get("resume_text", ""), result.get("cover_letter", ""),
                self._review_style)
        except Exception as e:
            self._review_count_resume.configure(text="Page counts unavailable.",
                                                text_color=MUTED_TEXT)
            self._review_count_cover.configure(text="")
            self._log_message(f"Page counts unavailable: {e}", "warning")
            return
        if resume_pages > 2:
            self._review_count_resume.configure(
                text=f"Resume is {_pages_text(resume_pages)}, over the 2 page target. (PDF count)",
                text_color=AMBER_TEXT)
        else:
            self._review_count_resume.configure(
                text=f"Resume: {_pages_text(resume_pages)} (PDF, limit 2)",
                text_color=MUTED_TEXT)
        if cover_pages > 1:
            self._review_count_cover.configure(
                text=f"Cover letter is {_pages_text(cover_pages)}, over the 1 page target. (PDF count)",
                text_color=AMBER_TEXT)
        else:
            self._review_count_cover.configure(
                text=f"Cover letter: {_pages_text(cover_pages)} (PDF, limit 1)",
                text_color=MUTED_TEXT)

    def _preview_text_widget(self, box):
        """The tk.Text behind a CTkTextbox. CTkTextbox forbids font
        options on tags, so formatting tags go to the inner widget,
        where they render at true point sizes."""
        return getattr(box, "_textbox", box)

    def _render_formatted_resume(self, box, resume_text, style):
        """Fill a read-only preview box with the formatted resume:
        parsed blocks, style fonts, markers stripped."""
        blocks = parse_structured_resume(resume_text)
        lines = [(block["text"], block["type"]) for block in blocks]
        self._fill_formatted_box(box, lines, style)

    def _render_formatted_cover(self, box, cover_text, style):
        """Fill a read-only preview box with the cover letter as body
        paragraphs: same style font and size, no header block."""
        lines = [(para.strip(), "cover") for para in (cover_text or "").split("\n")
                 if para.strip()]
        self._fill_formatted_box(box, lines, style)

    def _fill_formatted_box(self, box, lines, style):
        """Rebuild a preview box from (text, element) lines plus a style.
        The box content is a rendering; the raw text stays the source
        of truth and is never changed here."""
        text_widget = self._preview_text_widget(box)
        resolved = resolve_style(style)
        box.configure(state="normal")
        text_widget.delete("1.0", tk.END)
        for tag in list(text_widget.tag_names()):
            if tag.startswith("fmt_"):
                text_widget.tag_delete(tag)
        self._configure_preview_tags(text_widget, resolved)
        for text, element in lines:
            self._insert_formatted_line(text_widget, text, element)
        box.configure(state="disabled")

    def _configure_preview_tags(self, text_widget, resolved):
        """Formatting tags for one preview widget, from a resolved style.
        Tk rejects fractional point sizes, so preview fonts round to
        whole points; PDF counts use the exact sizes."""
        family = resolved["font"]
        sizes = resolved["sizes"]
        spacing = style_spacing(resolved["spacing"])
        header_justify = "center" if resolved["name_align"] == "center" else "left"
        specs = {
            "name": (sizes["name"], True, False, INK, header_justify),
            "tagline": (sizes["tagline"], True, False, INK, header_justify),
            "contact": (sizes["contact"], False, False, MUTED_TEXT, header_justify),
            "section": (sizes["section"], True, False, INK, "left"),
            "job": (sizes["job"], True, False, INK, "left"),
            "job_meta": (sizes["job_meta"], False, True, MUTED_TEXT, "left"),
            "bullet": (sizes["body"], False, False, BODY_TEXT, "left"),
            "paragraph": (sizes["body"], False, False, BODY_TEXT, "left"),
            "cover": (sizes["body"], False, False, BODY_TEXT, "left"),
        }
        for element, (size, bold, italic, color, justify) in specs.items():
            before, after = spacing["paragraph" if element == "cover" else element]
            base = {"font": self._preview_font(family, size, bold, italic),
                    "justify": justify, "spacing1": before, "spacing3": after,
                    "foreground": color}
            if element == "bullet":
                base["lmargin1"] = 18
                base["lmargin2"] = 18
            text_widget.tag_config(f"fmt_{element}", **base)
            bolded = dict(base)
            bolded["font"] = self._preview_font(family, size, True, italic)
            text_widget.tag_config(f"fmt_{element}_b", **bolded)
        text_widget.tag_config("fmt_rule",
                               font=self._preview_font(family, 8, False, False),
                               foreground="#999999",
                               spacing3=spacing["rule"][1])

    def _preview_font(self, family, size, bold, italic):
        """A tkinter font tuple at whole points. Fractional sizes are
        rejected by Tk, so 10.5 renders at 11 and 9.5 at 10."""
        parts = [family, int(size + 0.5)]
        if bold:
            parts.append("bold")
        if italic:
            parts.append("italic")
        return tuple(parts)

    def _insert_formatted_line(self, text_widget, text, element):
        """Insert one rendered line: bold segments in the bold tag, the
        rest in the element tag. Section headers get a rule line below;
        bullets get a bullet glyph. Markers are stripped, never shown."""
        tag = f"fmt_{element}"
        bold_tag = f"{tag}_b"
        if element == "bullet":
            text_widget.insert(tk.END, "\u2022 ", tag)
        for segment, is_bold in split_bold_runs(text):
            text_widget.insert(tk.END, segment, bold_tag if is_bold else tag)
        text_widget.insert(tk.END, "\n", tag)
        if element == "section":
            text_widget.insert(tk.END, "\u2500" * 40 + "\n", "fmt_rule")

    def _record_style(self, record):
        """The saved style for a record, or the default when none was
        saved or the stored value is unreadable."""
        raw = (record or {}).get("style_json")
        if not raw:
            return resolve_style(None)
        try:
            return resolve_style(json.loads(raw))
        except Exception:
            return resolve_style(None)

    def _separate_counts_for_selection(self, style):
        """Resume and cover page counts for the selected application,
        from the saved files and the given style. Returns (None, None)
        when the counts cannot be computed, so the export still
        succeeds without guessed numbers."""
        try:
            resume_text = Path(self.current_selected_app["resume_path"]).read_text(encoding="utf-8")
            cover_path = self.current_selected_app.get("cover_letter_path")
            cover_text = ""
            if cover_path and cover_path != "None" and os.path.exists(cover_path):
                cover_text = Path(cover_path).read_text(encoding="utf-8")
            return separate_page_counts(resume_text, cover_text, style)
        except Exception as e:
            self._log_message(f"Page counts unavailable: {e}", "warning")
            return (None, None)

    def _style_review_button(self, button, text, style, command):
        """Restyle one of the three review buttons for the current state."""
        styles = {
            "primary": {"fg_color": BLUE, "hover_color": BLUE_HOVER,
                        "text_color": CARD_BG, "border_width": 0},
            "outline": {"fg_color": CARD_BG, "hover_color": PAGE_BG,
                        "text_color": INK, "border_width": 1,
                        "border_color": ENTRY_BORDER},
            "amber": {"fg_color": CARD_BG, "hover_color": AMBER_BG,
                      "text_color": AMBER_TEXT, "border_width": 1,
                      "border_color": AMBER},
            "gray": {"fg_color": GRAY_BG, "hover_color": ENTRY_BORDER,
                     "text_color": GRAY_TEXT, "border_width": 0},
        }
        button.configure(text=text, command=command, **styles[style])

    def _fill_review_box(self, box, text):
        """Replace the content of a read-only review textbox."""
        box.configure(state="normal")
        box.delete("1.0", tk.END)
        box.insert("1.0", text)
        box.configure(state="disabled")

    def _highlight_flags(self, box, flags):
        """Highlight the flagged lines in a formatted preview. The flag
        line is raw text with markers; strip them, then search the
        rendered text. Falls back to the flagged value. A flag with no
        matching line still shows its card, and the miss is logged
        once, never an error."""
        box.configure(state="normal")
        box.tag_config("flag", background=FLAG_HIGHLIGHT)
        rendered = box.get("1.0", tk.END).splitlines()
        for flag in flags:
            needle = strip_preview_markers(flag.get("line") or "")
            if not needle:
                needle = (flag.get("value") or "").strip()
            matched = bool(needle) and self._tag_matching_line(box, rendered, needle)
            if not matched:
                value = (flag.get("value") or "").strip()
                if value and value != needle:
                    matched = self._tag_matching_line(box, rendered, value)
            if not matched:
                identity = (flag.get("kind", ""), flag.get("value", ""))
                if identity not in self._logged_highlight_misses:
                    self._logged_highlight_misses.add(identity)
                    self._log_message(
                        f"Flag highlight: no rendered line matched flag {flag.get('value', '')}",
                        "warning")
        box.configure(state="disabled")

    def _tag_matching_line(self, box, lines, needle):
        """Tag the first rendered line containing the needle."""
        for index, line in enumerate(lines, start=1):
            if needle in line:
                box.tag_add("flag", f"{index}.0", f"{index}.end")
                return True
        return False

    def _review_back_to_job(self):
        """Leave the review for the form, with fields and score intact.
        The pending review is abandoned and logged as cancelled."""
        self._abandon_review()
        self._show_view("new")

    def _abandon_review(self):
        """Log the pending review as cancelled and clear it. No navigation."""
        pending = self._pending_review
        if pending is None:
            return
        self._pending_review = None
        self._log_grounding_run(pending["filing_title"], pending["filing_company"],
                                pending["match_score"], pending["flags"],
                                "cancelled", None)
        self._log_message("Tailoring cancelled after grounding review", "info")

    def _review_abandon(self):
        """Discard or Cancel: save nothing, return to the form intact."""
        self._abandon_review()
        self._show_view("new")

    def _review_save(self):
        """Clean state Save. Logs the pending decision, which is edited
        when an edit round cleaned the flags, accepted otherwise."""
        pending = self._pending_review
        if pending is None:
            return
        self._do_review_save(pending["decision"])

    def _review_save_as_is(self):
        """Flagged state Save. Accepting the flags is always logged as
        accepted, even after an edit round."""
        if self._pending_review is None:
            return
        self._do_review_save("accepted")

    def _do_review_save(self, decision):
        """Save the reviewed output, log the grounding run, and move to
        Applications. On a save failure the review stays open to retry."""
        pending = self._pending_review
        result = pending["result"]
        try:
            output_paths = self.save_outputs(
                result['resume_text'],
                result['cover_letter'],
                pending["filing_title"],
                pending["filing_company"],
                pending["job_description"],
                pending["match_score"],
                self.match_data,
                style=self._review_style
            )
            self._log_grounding_run(pending["filing_title"], pending["filing_company"],
                                    pending["match_score"], pending["flags"],
                                    decision, output_paths)
        except Exception as e:
            messagebox.showerror("Save Error", f"Error saving files: {e}")
            self._log_message(f"Save error: {e}", "error")
            return
        self._pending_review = None
        self._session_tailored += 1
        self.clear_fields()
        self._log_message("Files saved successfully", "info")
        self._show_view("applications")

    def _review_edit(self):
        """Edit the tailored output, then recheck grounding. The loop is
        capped at 5 rounds; still flagged after 5 edits saves nothing."""
        pending = self._pending_review
        if pending is None:
            return
        result = pending["result"]
        edited = self._show_grounding_edit_dialog(result.get("resume_text", ""),
                                                  result.get("cover_letter", ""))
        if edited is None:
            return
        edited_resume, edited_cover = edited
        if not edited_resume or not edited_cover:
            self._abandon_review()
            self._show_view("new")
            return
        pending["result"] = {"resume_text": edited_resume, "cover_letter": edited_cover,
                             "grounding_flags": pending["flags"]}
        pending["decision"] = "edited"
        pending["rounds"] += 1
        try:
            source_facts = extract_source_facts(pending["source_resume_text"])
            recheck = check_grounding(source_facts, edited_resume, edited_cover,
                                      target_company=pending["prompt_company"],
                                      target_job_title=pending["prompt_title"])
            pending["flags"] = recheck.get("flags", [])
        except Exception as e:
            pending["flags"] = [{"kind": "error", "value": str(e), "where": "resume",
                                 "line": "",
                                 "source_note": "grounding check failed, needs human review"}]
        self._logged_highlight_misses = set()
        if pending["flags"] and pending["rounds"] >= 5:
            self._abandon_review()
            messagebox.showinfo("Grounding review",
                                "Still flagged after several edits. Nothing was saved.")
            self._show_view("new")
            return
        self._render_review()

    def _show_grounding_edit_dialog(self, resume_text, cover_letter):
        """Let the user edit the tailored output. Returns (resume, cover) or None."""
        outcome = {"resume": None, "cover": None}
        dialog = ctk.CTkToplevel(self.master)
        dialog.title("Edit tailored output")
        dialog.geometry("800x600")
        dialog.transient(self.master)
        dialog.grab_set()

        ctk.CTkLabel(dialog, text="Tailored Resume", font=self._font_button_small,
                     text_color=INK, anchor="w").pack(padx=15, pady=(15, 5), anchor=tk.W)
        resume_box = ctk.CTkTextbox(dialog, wrap="word", font=self._font_body,
                                    fg_color=CARD_BG, border_width=1,
                                    border_color=ENTRY_BORDER, corner_radius=8)
        resume_box.pack(padx=15, pady=5, fill=tk.BOTH, expand=True)
        resume_box.insert("1.0", resume_text)

        ctk.CTkLabel(dialog, text="Cover Letter", font=self._font_button_small,
                     text_color=INK, anchor="w").pack(padx=15, pady=(15, 5), anchor=tk.W)
        cover_box = ctk.CTkTextbox(dialog, wrap="word", font=self._font_body,
                                   fg_color=CARD_BG, border_width=1,
                                   border_color=ENTRY_BORDER, corner_radius=8)
        cover_box.pack(padx=15, pady=5, fill=tk.BOTH, expand=True)
        cover_box.insert("1.0", cover_letter)

        def confirm():
            outcome["resume"] = resume_box.get("1.0", tk.END).strip()
            outcome["cover"] = cover_box.get("1.0", tk.END).strip()
            dialog.destroy()

        def cancel():
            dialog.destroy()

        buttons = ctk.CTkFrame(dialog, fg_color="transparent", corner_radius=0)
        buttons.pack(pady=15)
        self._primary_button(buttons, "Check and save", confirm).grid(row=0, column=0, padx=5)
        self._outline_button(buttons, "Cancel edit", cancel).grid(row=0, column=1, padx=5)

        dialog.wait_window()
        if outcome["resume"] is None:
            return None
        return outcome["resume"], outcome["cover"]

    def _show_extraction_confirm(self, candidates, job_description):
        """Ask the user to confirm extracted names before tailoring.

        Returns a dict of field name to confirmed True/False, or None
        when the user cancels the run. Nothing is pre-checked.
        """
        outcome = {"confirmed": None}
        dialog = ctk.CTkToplevel(self.master)
        dialog.title("Confirm extracted names")
        dialog.geometry("650x400")
        dialog.transient(self.master)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text="These names were not in the form. Extraction found them in the job description text. Check each one against the sentence shown, then choose what to use. Nothing is used unless you check it.",
            font=self._font_body, text_color=BODY_TEXT, anchor="w",
            wraplength=600, justify="left",
        ).pack(padx=15, pady=15, anchor=tk.W)

        checks = {}
        for field, label in (("job_title", "Job title"), ("company", "Company")):
            if field not in candidates:
                continue
            value = candidates[field]
            var = tk.BooleanVar(value=False)
            checks[field] = var
            ctk.CTkCheckBox(dialog, text=f"{label}: {value}", variable=var,
                            font=self._font_body, text_color=INK).pack(padx=15, pady=5, anchor=tk.W)
            ctk.CTkLabel(
                dialog,
                text=f"From the posting: {find_evidence(value, job_description)}",
                font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                wraplength=600, justify="left",
            ).pack(padx=35, pady=(0, 5), anchor=tk.W)

        def choose_use():
            outcome["confirmed"] = {field: var.get() for field, var in checks.items()}
            dialog.destroy()

        def choose_unnamed():
            outcome["confirmed"] = {field: False for field in checks}
            dialog.destroy()

        def choose_cancel():
            outcome["confirmed"] = None
            dialog.destroy()

        buttons = ctk.CTkFrame(dialog, fg_color="transparent", corner_radius=0)
        buttons.pack(pady=15)
        self._primary_button(buttons, "Tailor with confirmed names", choose_use).grid(row=0, column=0, padx=5)
        self._outline_button(buttons, "Tailor without naming", choose_unnamed).grid(row=0, column=1, padx=5)
        self._gray_button(buttons, "Cancel", choose_cancel).grid(row=0, column=2, padx=5)

        dialog.wait_window()
        return outcome["confirmed"]
    def _log_grounding_run(self, job_title, company, match_score, flags, decision, output_paths):
        """Append one JSONL record per tailoring run. No resume or job text."""
        try:
            counts = {}
            for flag in flags or []:
                kind = flag.get("kind", "unknown")
                counts[kind] = counts.get(kind, 0) + 1
            resume_path = None
            try:
                active = self.resume_model.get_active_resume()
                if active:
                    resume_path = active.get("file_path")
            except Exception:
                resume_path = None
            record = {
                "timestamp": datetime.now().isoformat(),
                "job_title": job_title,
                "company": company,
                "resume_path": resume_path,
                "match_score": match_score,
                "flag_counts": counts,
                "decision": decision,
                "output_paths": output_paths,
            }
            log_dir = project_root / "database"
            log_dir.mkdir(parents=True, exist_ok=True)
            with open(log_dir / "grounding_log.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except Exception as e:
            self._log_message(f"Grounding log write failed: {e}", "warning")

    def _build_applications_view(self, view):
        """Applications: saved list with score and gate, three previews,
        export bar. Refusals never appear here; nothing was saved."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=1)
        view.grid_rowconfigure(2, weight=0)
        view.grid_rowconfigure(3, weight=0)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "Applications",
                         "Saved applications. Each row is one tailored set, kept together.")

        list_card = self._card(view)
        list_card.grid(row=1, column=0, sticky="nsew", padx=16, pady=(12, 0))
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(0, weight=0)
        list_card.grid_rowconfigure(1, weight=0)
        list_card.grid_rowconfigure(2, weight=0)
        list_card.grid_rowconfigure(3, weight=1)
        list_card.grid_rowconfigure(4, weight=0)
        ctk.CTkLabel(list_card, text="Saved applications", font=self._font_card_title,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w",
                                                      padx=16, pady=(14, 0))
        ctk.CTkLabel(list_card, text="Select a row to preview its three documents below.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=1, column=0, sticky="w", padx=16, pady=(2, 0))
        header = ctk.CTkFrame(list_card, fg_color=CARD_BG, corner_radius=0)
        header.grid(row=2, column=0, sticky="ew", padx=(16, 32), pady=(8, 0))
        header.grid_columnconfigure(0, weight=3)
        header.grid_columnconfigure(1, weight=2)
        header.grid_columnconfigure(2, weight=2)
        header.grid_columnconfigure(3, weight=1)
        header.grid_columnconfigure(4, weight=1)
        for column, label in enumerate(["JOB TITLE", "COMPANY", "DATE", "SCORE", "GATE"]):
            self._section_label(header, label).grid(row=0, column=column, sticky="w")
        self._applications_rows = ctk.CTkScrollableFrame(list_card, fg_color=CARD_BG,
                                                         corner_radius=0, border_width=0)
        self._applications_rows.grid(row=3, column=0, sticky="nsew", padx=8, pady=(4, 0))
        self._applications_rows.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(list_card,
                     text="Refusals never reach this list, because nothing was saved. Refusals stay visible on Overview.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=700, justify="left").grid(row=4, column=0, sticky="w",
                                                          padx=16, pady=(8, 12))

        previews = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        previews.grid(row=2, column=0, sticky="nsew", padx=16, pady=(12, 0))
        previews.grid_columnconfigure(0, weight=1)
        previews.grid_columnconfigure(1, weight=1)
        previews.grid_columnconfigure(2, weight=1)
        previews.grid_rowconfigure(0, weight=1)
        self.job_description_text = self._preview_card(previews, "Job description", 0,
                                                       self._font_body)
        self.tailored_resume_text = self._preview_card(previews, "Tailored resume", 1,
                                                       self._font_mono_small)
        self.cover_letter_text = self._preview_card(previews, "Cover letter", 2,
                                                    self._font_mono_small)

        export_card = self._card(view)
        export_card.grid(row=3, column=0, sticky="ew", padx=16, pady=(12, 12))
        export_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(export_card, text="Export the selected application",
                     font=self._font_card_title, text_color=INK, anchor="w").grid(
                         row=0, column=0, sticky="w", padx=16, pady=(14, 0))
        export_row = ctk.CTkFrame(export_card, fg_color=CARD_BG, corner_radius=0)
        export_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(8, 0))
        export_row.grid_columnconfigure(0, weight=0)
        export_row.grid_columnconfigure(1, weight=0)
        export_row.grid_columnconfigure(2, weight=1)
        export_row.grid_columnconfigure(3, weight=0)
        export_row.grid_columnconfigure(4, weight=0)
        export_row.grid_columnconfigure(5, weight=0)
        export_row.grid_columnconfigure(6, weight=0)
        ctk.CTkLabel(export_row, text="Format", font=self._font_body,
                     text_color=BODY_TEXT, anchor="w").grid(row=0, column=0, sticky="w")
        self.export_format_var = tk.StringVar(value="PDF")
        export_menu = ctk.CTkOptionMenu(
            export_row, variable=self.export_format_var,
            values=["PDF", "Word (.docx)", "Plain Text (.txt)", "ATS-Optimized"],
            fg_color=CARD_BG, button_color=CARD_BG, button_hover_color=PAGE_BG,
            text_color=INK, dropdown_fg_color=CARD_BG,
            dropdown_text_color=INK,
            corner_radius=8, height=36, font=self._font_body, width=170)
        export_menu.grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.export_button = self._primary_button(export_row, "Export Documents",
                                                  self._export_documents)
        self.export_button.grid(row=0, column=3, sticky="e", padx=(8, 0))
        self.export_button.configure(state="disabled")
        self.refresh_apps_button = self._outline_button(export_row, "Refresh Applications",
                                                        self._refresh_applications_list)
        self.refresh_apps_button.grid(row=0, column=4, sticky="e", padx=(8, 0))
        self.delete_button = self._outline_button(export_row, "Delete Selected",
                                                  self._delete_selected_application)
        self.delete_button.grid(row=0, column=5, sticky="e", padx=(8, 0))
        self.delete_button.configure(state="disabled")
        self.open_folder_button = self._outline_button(export_row, "Open Folder",
                                                       self._open_selected_app_folder)
        self.open_folder_button.grid(row=0, column=6, sticky="e", padx=(8, 0))
        self.open_folder_button.configure(state="disabled")
        ctk.CTkLabel(export_card, text="Export opens a save dialog. Delete removes the selected application record.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=2, column=0, sticky="w", padx=16, pady=(8, 14))
        self._refresh_applications_list()

    def _preview_card(self, parent, title, column, font):
        """One of the three side-by-side preview panes."""
        card = self._card(parent)
        card.grid(row=0, column=column, sticky="nsew",
                  padx=(0, 6) if column == 0 else ((6, 0) if column == 2 else 6))
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(card, text=title, font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w",
                                                      padx=16, pady=(12, 0))
        box = ctk.CTkTextbox(card, wrap="word", font=font, fg_color=CARD_BG, height=110,
                             border_width=1, border_color=ENTRY_BORDER, corner_radius=8)
        box.grid(row=1, column=0, sticky="nsew", padx=12, pady=(8, 12))
        box.configure(state="disabled")
        return box

    def _refresh_applications_list(self):
        """Refresh the applications list rows."""
        if not hasattr(self, "_applications_rows"):
            return
        for child in self._applications_rows.winfo_children():
            child.destroy()
        applications = self.db_manager.get_all_applications()
        if not applications:
            ctk.CTkLabel(self._applications_rows,
                         text="No saved applications yet. Tailored documents appear here after you save them in Review.",
                         font=self._font_body, text_color=MUTED_TEXT, anchor="w",
                         wraplength=700, justify="left").grid(row=0, column=0, sticky="w",
                                                              padx=8, pady=8)
            return
        for row, app in enumerate(applications):
            # Format date (handle both formats with and without microseconds)
            try:
                # Try with microseconds first
                dt = datetime.strptime(app['created_at'], '%Y-%m-%d %H:%M:%S.%f')
            except ValueError:
                # Fall back to without microseconds
                dt = datetime.strptime(app['created_at'], '%Y-%m-%d %H:%M:%S')
            # Format consistently with more readable format
            created_at = dt.strftime('%m/%d/%Y %H:%M')
            score = app.get('match_score') or 0
            has_score = bool(score) or bool(app.get('match_summary'))
            selected = str(app['id']) == str(self._selected_app_id)
            row_frame = ctk.CTkFrame(self._applications_rows,
                                     fg_color=ROW_SELECTED_BG if selected else CARD_BG,
                                     corner_radius=8)
            row_frame.grid(row=row, column=0, sticky="ew", padx=8, pady=2)
            row_frame.grid_columnconfigure(0, weight=3)
            row_frame.grid_columnconfigure(1, weight=2)
            row_frame.grid_columnconfigure(2, weight=2)
            row_frame.grid_columnconfigure(3, weight=1)
            row_frame.grid_columnconfigure(4, weight=1)
            app_id = app['id']
            labels = []
            title_label = ctk.CTkLabel(row_frame, text=app['job_title'],
                                       font=self._font_button_small, text_color=INK, anchor="w")
            title_label.grid(row=0, column=0, sticky="w", padx=8, pady=8)
            labels.append(title_label)
            company_label = ctk.CTkLabel(row_frame, text=app['company_name'],
                                         font=self._font_body, text_color=BODY_TEXT, anchor="w")
            company_label.grid(row=0, column=1, sticky="w", padx=8, pady=8)
            labels.append(company_label)
            date_label = ctk.CTkLabel(row_frame, text=created_at,
                                      font=self._font_body, text_color=BODY_TEXT, anchor="w")
            date_label.grid(row=0, column=2, sticky="w", padx=8, pady=8)
            labels.append(date_label)
            score_label = ctk.CTkLabel(row_frame, text=str(score) if has_score else "No score",
                                       font=self._font_button_small, text_color=INK, anchor="w")
            score_label.grid(row=0, column=3, sticky="w", padx=8, pady=8)
            labels.append(score_label)
            if not has_score:
                gate_pill = self._pill(row_frame, "NOT SCORED", "gray")
            elif score >= self.current_threshold:
                gate_pill = self._pill(row_frame, "GATE OPEN", "green")
            else:
                gate_pill = self._pill(row_frame, "GATE LOCKED", "amber")
            gate_pill.grid(row=0, column=4, sticky="w", padx=8, pady=8)
            labels.append(gate_pill)
            row_frame.bind("<Button-1>", lambda e, a=app_id: self._on_application_select(a))
            for label in labels:
                label.bind("<Button-1>", lambda e, a=app_id: self._on_application_select(a))

    def _on_application_select(self, app_id):
        """Handle application selection in the list."""
        applications = self.db_manager.get_all_applications()
        selected_app = None
        for app in applications:
            if str(app["id"]) == str(app_id):
                selected_app = app
                break

        if selected_app:
            # Store match score for export functionality
            self.current_selected_app = selected_app
            self._selected_app_id = selected_app["id"]

            # Load job description content
            try:
                job_desc_path = selected_app.get("job_description_path")
                # Handle both None and string 'None' cases
                if job_desc_path and job_desc_path != 'None' and os.path.exists(job_desc_path):
                    with open(job_desc_path, "r", encoding="utf-8") as f:
                        job_description_content = f.read()
                    self._set_preview_text(self.job_description_text, job_description_content)
                else:
                    self._set_preview_text(self.job_description_text,
                                           "Job description not available.")
            except Exception as e:
                self._set_preview_text(self.job_description_text,
                                       f"Error loading job description: {e}")

            # Load resume content, formatted with the saved style
            try:
                with open(selected_app["resume_path"], "r", encoding="utf-8") as f:
                    resume_content = f.read()
            except Exception as e:
                self._set_preview_text(self.tailored_resume_text,
                                       f"Error loading resume: {e}")
            else:
                try:
                    self._render_formatted_resume(self.tailored_resume_text, resume_content,
                                                  self._record_style(selected_app))
                except Exception:
                    self._set_preview_text(self.tailored_resume_text, resume_content)

            # Load cover letter content, formatted with the saved style
            try:
                with open(selected_app["cover_letter_path"], "r", encoding="utf-8") as f:
                    cover_letter_content = f.read()
            except Exception as e:
                self._set_preview_text(self.cover_letter_text,
                                       f"Error loading cover letter: {e}")
            else:
                try:
                    self._render_formatted_cover(self.cover_letter_text, cover_letter_content,
                                                 self._record_style(selected_app))
                except Exception:
                    self._set_preview_text(self.cover_letter_text, cover_letter_content)

            # Enable export, delete, and open folder buttons
            self.export_button.configure(state="normal")
            self.delete_button.configure(state="normal")
            self.open_folder_button.configure(state="normal")
        else:
            self._set_preview_text(self.job_description_text, "")
            self._set_preview_text(self.tailored_resume_text, "")
            self._set_preview_text(self.cover_letter_text, "")
            self.export_button.configure(state="disabled")
            self.delete_button.configure(state="disabled")
            self.open_folder_button.configure(state="disabled")
        self._refresh_applications_list()

    def _set_preview_text(self, box, text):
        """Replace the content of a read-only preview textbox."""
        box.configure(state="normal")
        box.delete("1.0", tk.END)
        box.insert("1.0", text)
        box.configure(state="disabled")

    def _selected_app_folder(self):
        """Folder holding the selected application's documents.

        The resume path decides: new records live in their Applied
        folder, legacy records in the output folder. No special cases.
        """
        selected = getattr(self, 'current_selected_app', None) or {}
        resume_path = selected.get('resume_path') or ""
        if not resume_path:
            return ""
        return os.path.dirname(os.path.abspath(resume_path))

    def _export_documents(self):
        """Export current tailored documents in selected format"""
        if not hasattr(self, 'current_selected_app'):
            messagebox.showwarning("Export Error", "Please select an application first.")
            return
        
        # Get selected export format
        export_format = self.export_format_var.get()
        
        try:
            # Get job title and company for filename
            job_title = self.current_selected_app['job_title'].replace(' ', '_').replace('/', '_')
            company = self.current_selected_app['company_name'].replace(' ', '_').replace('/', '_')
            
            # Handle different export formats
            if export_format == "PDF":
                self._export_as_pdf(job_title, company)
            elif export_format == "Word (.docx)":
                self._export_as_word(job_title, company)
            elif export_format == "Plain Text (.txt)":
                self._export_as_text(job_title, company)
            elif export_format == "ATS-Optimized":
                self._export_as_ats_optimized(job_title, company)
            else:
                messagebox.showerror("Export Error", f"Unsupported export format: {export_format}")
        
        except Exception as e:
            messagebox.showerror("Export Error", f"Failed to export documents: {str(e)}")
            self._log_message(f"Export error: {e}", "error")
    def _export_as_pdf(self, job_title, company):
        """Export current tailored documents as styled PDF"""
        try:
            # Ask user for save location
            file_path = filedialog.asksaveasfilename(
                defaultextension=".pdf",
                filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
                initialdir=self._selected_app_folder(),
                initialfile=f"{company}_{job_title}_Application.pdf"
            )

            if not file_path:
                return

            style = self._record_style(self.current_selected_app)
            format_resume_file(
                self.current_selected_app['resume_path'],
                file_path,
                fmt="pdf",
                cover_letter_path=self.current_selected_app.get('cover_letter_path'),
                style=style,
            )
            resume_pages, cover_pages = self._separate_counts_for_selection(style)

            if resume_pages is not None and resume_pages > 2:
                self._offer_condense_flow(file_path)
            elif resume_pages is None:
                messagebox.showinfo("PDF Export",
                                    f"Documents exported successfully to:\n{file_path}")
            else:
                msg = (f"Documents exported successfully to:\n{file_path}\n\n"
                       f"Resume: {_pages_text(resume_pages)} (limit 2)\n"
                       f"Cover letter: {_pages_text(cover_pages)} (limit 1)")
                if cover_pages > 1:
                    msg += (f"\n\nCover letter is {_pages_text(cover_pages)}, "
                            f"over the 1 page target.")
                messagebox.showinfo("PDF Export", msg)
            if resume_pages is None:
                self._log_message(f"PDF exported to: {file_path}", "info")
            else:
                self._log_message(
                    f"PDF exported to: {file_path} "
                    f"(resume {_pages_text(resume_pages)}, "
                    f"cover letter {_pages_text(cover_pages)})", "info")

        except ImportError:
            messagebox.showerror("PDF Export Error", "ReportLab library not found. Please install it with: pip install reportlab")
            self._log_message("ReportLab not installed for PDF export", "error")
        except Exception:
            raise  # Re-raise to be caught by parent method
    def _offer_condense_flow(self, file_path):
        """Resume ran over 2 pages: offer AI-suggested condense options."""
        from condense import suggest_condense_options

        proceed = messagebox.askyesno(
            "Resume Over 2 Pages",
            "The resume runs over 2 pages.\n\n"
            "Would you like the AI to suggest specific options for tightening it?\n"
            "You pick which suggestions to apply; nothing is cut without your approval.",
        )
        if not proceed:
            messagebox.showinfo(
                "PDF Export",
                f"Documents exported successfully to:\n{file_path}\n\nNote: resume is over 2 pages.",
            )
            return

        try:
            with open(self.current_selected_app['resume_path'], 'r', encoding='utf-8') as f:
                resume_text = f.read()
            options = suggest_condense_options(resume_text)
        except Exception as e:
            messagebox.showerror("Condense Error", f"Could not get condense suggestions: {e}")
            return

        if not options:
            messagebox.showinfo("Condense", "The AI had no condense suggestions.")
            return

        self._show_condense_dialog(options, resume_text, file_path)
    def _export_as_word(self, job_title, company):
        """Export current tailored documents as styled Word document"""
        try:
            # Ask user for save location
            file_path = filedialog.asksaveasfilename(
                defaultextension=".docx",
                filetypes=[("Word files", "*.docx"), ("All files", "*.*")],
                initialdir=self._selected_app_folder(),
                initialfile=f"{company}_{job_title}_Application.docx"
            )

            if not file_path:
                return

            style = self._record_style(self.current_selected_app)
            format_resume_file(
                self.current_selected_app['resume_path'],
                file_path,
                fmt="docx",
                cover_letter_path=self.current_selected_app.get('cover_letter_path'),
                style=style,
            )

            msg = f"Documents exported successfully to:\n{file_path}"
            _, cover_pages = self._separate_counts_for_selection(style)
            if cover_pages is not None and cover_pages > 1:
                msg += (f"\n\nCover letter is {_pages_text(cover_pages)}, "
                        f"over the 1 page target. (PDF count)")
            messagebox.showinfo("Word Export", msg)
            self._log_message(f"Word document exported to: {file_path}", "info")

        except ImportError:
            messagebox.showerror("Word Export Error", "python-docx library not found. Please install it with: pip install python-docx")
            self._log_message("python-docx not installed for Word export", "error")
        except Exception:
            raise  # Re-raise to be caught by parent method
    def _export_as_text(self, job_title, company):
        """Export current tailored documents as plain text files"""
        try:
            # Ask user for save location for zip file
            file_path = filedialog.asksaveasfilename(
                defaultextension=".zip",
                filetypes=[("ZIP files", "*.zip"), ("All files", "*.*")],
                initialdir=self._selected_app_folder(),
                initialfile=f"{company}_{job_title}_Application.zip"
            )
            
            if not file_path:
                return
            
            import zipfile
            
            # Create zip file with all documents
            with zipfile.ZipFile(file_path, 'w') as zipf:
                # Add resume
                with open(self.current_selected_app['resume_path'], 'r', encoding='utf-8') as f:
                    zipf.writestr(f"{job_title}_resume.txt", f.read())
                
                # Add cover letter
                with open(self.current_selected_app['cover_letter_path'], 'r', encoding='utf-8') as f:
                    zipf.writestr(f"{job_title}_cover_letter.txt", f.read())
                
                # Add job description if available
                job_desc_path = self.current_selected_app.get('job_description_path')
                if job_desc_path and job_desc_path != 'None' and os.path.exists(job_desc_path):
                    with open(job_desc_path, 'r', encoding='utf-8') as f:
                        zipf.writestr(f"{job_title}_job_description.txt", f.read())
            
            messagebox.showinfo("Text Export", f"Documents exported successfully to:\n{file_path}")
            self._log_message(f"Text files exported to ZIP: {file_path}", "info")
            
        except Exception:
            raise  # Re-raise to be caught by parent method
    def _export_as_ats_optimized(self, job_title, company):
        """Export current tailored documents as ATS-optimized plain text"""
        try:
            # Ask user for save location
            file_path = filedialog.asksaveasfilename(
                defaultextension=".txt",
                filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
                initialdir=self._selected_app_folder(),
                initialfile=f"{company}_{job_title}_ATS_Optimized.txt"
            )
            
            if not file_path:
                return
            
            # Read all content
            with open(self.current_selected_app['resume_path'], 'r', encoding='utf-8') as f:
                resume_content = f.read()
            
            with open(self.current_selected_app['cover_letter_path'], 'r', encoding='utf-8') as f:
                cover_letter_content = f.read()
            
            # Create ATS-optimized content (remove special formatting, extra spaces, etc.)
            ats_content = f"""JOB APPLICATION FOR: {company} - {job_title}

TAILORING DATE: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

=====================
TAILORING SCORE: {self.current_selected_app.get('match_score', 'N/A')}
=====================

TAILORING NOTES:
This document has been optimized for Applicant Tracking Systems (ATS).
All formatting has been simplified for maximum compatibility.

=====================
RESUME
=====================
{resume_content}

=====================
COVER LETTER
=====================
{cover_letter_content}"""
            
            # Simplify for ATS (remove extra whitespace, normalize line endings)
            lines = [line.strip() for line in ats_content.split('\n')]
            ats_content = '\n'.join(lines)
            
            # Save to file
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(ats_content)
            
            messagebox.showinfo("ATS Export", f"ATS-optimized document exported successfully to:\n{file_path}")
            self._log_message(f"ATS-optimized text exported to: {file_path}", "info")
            
        except Exception:
            raise  # Re-raise to be caught by parent method
    def _delete_selected_application(self):
        """Delete the selected application record. Files stay on disk."""
        if not hasattr(self, 'current_selected_app'):
            messagebox.showwarning("Delete Error", "Please select an application first.")
            return

        confirm = messagebox.askyesno(
            "Delete Application",
            "Delete this application record?\n\n"
            "The record is removed from the list. The saved files stay "
            "on disk in the application folder.",
            icon='question', type='yesno')

        if not confirm:
            return

        try:
            app_id = self.current_selected_app['id']

            # Delete from database only. Files are never deleted here.
            self.db_manager.delete_application(app_id)

            # Clear the current selection and refresh the list
            self.current_selected_app = None
            self._selected_app_id = None
            self.job_description_text.delete("1.0", tk.END)
            self.tailored_resume_text.delete("1.0", tk.END)
            self.cover_letter_text.delete("1.0", tk.END)
            self.export_button.configure(state="disabled")
            self.delete_button.configure(state="disabled")
            self.open_folder_button.configure(state="disabled")
            self._refresh_applications_list()

            messagebox.showinfo("Delete Successful",
                                "Application record deleted.\n\n"
                                "The saved files were left on disk.")
            self._log_message("Application record deleted; files left on disk", "info")

        except Exception as e:
            messagebox.showerror("Delete Error", f"Failed to delete application: {str(e)}")
            self._log_message(f"Delete error: {e}", "error")

    def _open_selected_app_folder(self):
        """Open the selected application's folder in the file manager."""
        if not getattr(self, 'current_selected_app', None):
            messagebox.showwarning("Open Folder", "Please select an application first.")
            return
        folder = self._selected_app_folder()
        if not folder or not os.path.isdir(folder):
            messagebox.showwarning("Open Folder",
                                   "That application folder could not be found.")
            return
        try:
            if os.name == "nt":
                os.startfile(folder)
            elif sys.platform == "darwin":
                subprocess.run(["open", folder], check=True)
            else:
                subprocess.run(["xdg-open", folder], check=True)
            self._log_message(f"Opened application folder: {folder}", "info")
        except Exception as e:
            messagebox.showerror("Open Folder", f"Could not open the folder: {e}")
            self._log_message(f"Open folder error: {e}", "error")
    def save_outputs(self, tailored_resume, cover_letter, job_title, company, job_description, match_score=0, match_summary=None, style=None):
        """Save tailored documents to an Applied folder and show where they are.

        The style record saves with the application and is honored by
        PDF and Word exports. The saved text files are unchanged by
        style: raw structured text, as always."""
        try:
            # Create timestamp
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

            # One folder per application under Applied
            folder_name = build_output_base_name(company, job_title, timestamp)
            folder = APPLICATIONS_PATH / folder_name
            folder.mkdir(parents=True, exist_ok=True)

            # Save tailored resume
            resume_path = folder / "resume.txt"
            with open(resume_path, 'w', encoding='utf-8') as f:
                f.write(tailored_resume)

            # Save cover letter
            cover_letter_path = folder / "cover_letter.txt"
            with open(cover_letter_path, 'w', encoding='utf-8') as f:
                f.write(cover_letter)

            # Save job description
            job_description_path = folder / "job_description.txt"
            with open(job_description_path, 'w', encoding='utf-8') as f:
                f.write(job_description)

            # Add to database
            self.db_manager.add_application(
                job_title=job_title,
                company_name=company,
                job_url="",
                resume_path=str(resume_path),
                cover_letter_path=str(cover_letter_path),
                job_description_path=str(job_description_path),
                match_score=match_score,
                match_summary=json.dumps(match_summary) if match_summary else None,
                style_json=json.dumps(style) if style else None
            )

            # SHOW USER WHERE FILES ARE SAVED (Fix #2)
            messagebox.showinfo(
                "Files Saved Successfully",
                f"Tailored documents saved to:\n\n{folder}\n\n"
                f"Resume: resume.txt\n"
                f"Cover Letter: cover_letter.txt\n"
                f"Job Description: job_description.txt"
            )

            self._log_message(f"Files saved: {folder}", "info")
            return [str(resume_path), str(cover_letter_path), str(job_description_path)]
        except Exception as e:
            self._log_message(f"Error saving files: {e}", "error")
            raise

    def _build_resumes_view(self, view):
        """Resumes: list with ACTIVE pill, preview, upload/set active/delete,
        plus guidance boxes."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=1)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "Resumes",
                         "The resumes Threshold can tailor from. One is active, and the gate uses that one.")

        body = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        body.grid(row=1, column=0, sticky="nsew", padx=16, pady=(12, 12))
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        left_card = self._card(body)
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left_card.grid_columnconfigure(0, weight=1)
        left_card.grid_rowconfigure(3, weight=1)
        ctk.CTkLabel(left_card, text="Available resumes", font=self._font_card_title,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w",
                                                      padx=16, pady=(14, 0))
        ctk.CTkLabel(left_card, text="Select a resume to preview it. Set one active before analyzing.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=360, justify="left").grid(
                         row=1, column=0, sticky="w", padx=16)
        header = ctk.CTkFrame(left_card, fg_color=CARD_BG, corner_radius=0)
        header.grid(row=2, column=0, sticky="ew", padx=(16, 32), pady=(8, 0))
        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=0)
        self._section_label(header, "RESUME NAME").grid(row=0, column=0, sticky="w")
        self._section_label(header, "ACTIVE").grid(row=0, column=1, sticky="e")
        self._resume_rows = ctk.CTkScrollableFrame(left_card, fg_color=CARD_BG,
                                                   corner_radius=0, border_width=0, height=140)
        self._resume_rows.grid(row=3, column=0, sticky="nsew", padx=8, pady=(4, 0))
        self._resume_rows.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(left_card, text="The file paths shown are where the app keeps resume text today.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=350, justify="left").grid(row=4, column=0, sticky="w",
                                                          padx=16, pady=(6, 0))
        guide1 = ctk.CTkFrame(left_card, fg_color=PAGE_BG, corner_radius=10,
                              border_width=1, border_color=CARD_BORDER)
        guide1.grid(row=5, column=0, sticky="ew", padx=16, pady=(10, 0))
        ctk.CTkLabel(guide1, text="What the active resume controls",
                     font=self._font_button_small, text_color=INK, anchor="w").pack(
                         anchor="w", padx=12, pady=(10, 0))
        ctk.CTkLabel(guide1, text="Analyze Match scores the active resume against the posting. Tailoring rewrites the active resume. Change the active resume here, not in New Application.",
                     font=self._font_small, text_color=BODY_TEXT, anchor="w",
                     wraplength=330, justify="left").pack(anchor="w", padx=12, pady=(2, 10))
        guide2 = ctk.CTkFrame(left_card, fg_color=PAGE_BG, corner_radius=10,
                              border_width=1, border_color=CARD_BORDER)
        guide2.grid(row=6, column=0, sticky="ew", padx=16, pady=(8, 0))
        ctk.CTkLabel(guide2, text="If no resume is active",
                     font=self._font_button_small, text_color=INK, anchor="w").pack(
                         anchor="w", padx=12, pady=(10, 0))
        ctk.CTkLabel(guide2, text="Match analysis fails with no active resume. Upload one here first, then go back to New Application.",
                     font=self._font_small, text_color=BODY_TEXT, anchor="w",
                     wraplength=330, justify="left").pack(anchor="w", padx=12, pady=(2, 10))
        self.upload_button = self._primary_button(left_card, "Upload Resume",
                                                  self.upload_resume)
        self.upload_button.grid(row=7, column=0, sticky="ew", padx=16, pady=(12, 0))
        action_row = ctk.CTkFrame(left_card, fg_color=CARD_BG, corner_radius=0)
        action_row.grid(row=8, column=0, sticky="ew", padx=16, pady=(8, 0))
        action_row.grid_columnconfigure(0, weight=1)
        action_row.grid_columnconfigure(1, weight=1)
        self.set_active_button = self._outline_button(action_row, "Set as Active",
                                                      self.set_active_resume)
        self.set_active_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.resume_delete_button = self._outline_button(action_row, "Delete Selected",
                                                         self.delete_selected_resume)
        self.resume_delete_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ctk.CTkLabel(left_card, text="Uploading a resume sets it active. Deleting removes it from this list.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=350, justify="left").grid(row=9, column=0, sticky="w",
                                                          padx=16, pady=(8, 14))

        right_card = self._card(body)
        right_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(right_card, text="Resume preview", font=self._font_card_title,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w",
                                                      padx=16, pady=(14, 0))
        preview_frame = tk.Frame(right_card, bg=CARD_BG, highlightthickness=1,
                                 highlightbackground=CARD_BORDER)
        preview_frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=(8, 12))
        # Plain tk.Text, not CTkTextbox: the preview rendering uses tag
        # fonts, which CTkTextbox forbids. The widget is styled to match.
        self.resume_preview = tk.Text(preview_frame, wrap=tk.WORD, font=("Arial", 10),
                                      bg=CARD_BG, fg=INK, relief="flat", borderwidth=0,
                                      highlightthickness=0, padx=15, pady=15,
                                      width=1, height=1)
        preview_scroll = tk.Scrollbar(preview_frame, orient=tk.VERTICAL,
                                      command=self.resume_preview.yview)
        self.resume_preview.configure(yscrollcommand=preview_scroll.set)
        self.resume_preview.pack(side="left", fill="both", expand=True)
        preview_scroll.pack(side="right", fill="y")
        self._refresh_resume_list()

    def _refresh_resume_list(self):
        """Refresh the resume list rows."""
        if not hasattr(self, "_resume_rows"):
            return
        for child in self._resume_rows.winfo_children():
            child.destroy()
        resumes = self.resume_model.list_resumes()
        for row, resume in enumerate(resumes):
            selected = resume['file_path'] == self.selected_resume_path
            row_frame = ctk.CTkFrame(self._resume_rows,
                                     fg_color=ROW_SELECTED_BG if selected else CARD_BG,
                                     corner_radius=8)
            row_frame.grid(row=row, column=0, sticky="ew", padx=8, pady=2)
            row_frame.grid_columnconfigure(0, weight=1)
            row_frame.grid_columnconfigure(1, weight=0)
            name_frame = ctk.CTkFrame(row_frame, fg_color="transparent", corner_radius=0)
            name_frame.grid(row=0, column=0, sticky="w", padx=8, pady=8)
            name_label = ctk.CTkLabel(name_frame, text=resume['name'],
                                      font=self._font_button_small, text_color=INK, anchor="w")
            name_label.pack(anchor="w")
            shown_path = resume['file_path']
            if len(shown_path) > 34:
                shown_path = "..." + shown_path[-31:]
            path_label = ctk.CTkLabel(name_frame, text=shown_path,
                                      font=self._font_small, text_color=MUTED_TEXT, anchor="w")
            path_label.pack(anchor="w")
            if resume['is_active']:
                status = self._pill(row_frame, "ACTIVE", "green")
            else:
                status = ctk.CTkLabel(row_frame, text="Not active", font=self._font_small,
                                      text_color=MUTED_TEXT, anchor="e")
            status.grid(row=0, column=1, sticky="e", padx=8, pady=8)
            path = resume['file_path']
            row_frame.bind("<Button-1>", lambda e, p=path: self._on_resume_select(p))
            name_frame.bind("<Button-1>", lambda e, p=path: self._on_resume_select(p))
            name_label.bind("<Button-1>", lambda e, p=path: self._on_resume_select(p))
            path_label.bind("<Button-1>", lambda e, p=path: self._on_resume_select(p))
            status.bind("<Button-1>", lambda e, p=path: self._on_resume_select(p))

        # Set active resume id
        active_resume = self.resume_model.get_active_resume()
        if active_resume:
            self.active_resume_id = active_resume['id']
        self._refresh_status_strip()

    def _on_resume_select(self, resume_path):
        """Handle resume selection in the resume list."""
        if not resume_path:
            return
        # A different resume means the stored match no longer applies
        self._invalidate_match()
        self.selected_resume_path = resume_path
        resumes = self.resume_model.list_resumes()
        for resume in resumes:
            if resume['file_path'] == resume_path:
                self._selected_resume_name = resume['name']
                break
        try:
            with open(resume_path, 'r', encoding='utf-8') as f:
                content = f.read()
            self._render_resume_preview(content)
        except Exception as e:
            self._log_message(f"Error loading resume preview: {e}", "error")
        self._refresh_resume_list()

    def _render_resume_preview(self, content):
        """Apply the resume preview fixes and render into the preview pane."""
        # Apply comprehensive fixes to resume content

        # Comprehensive resume formatting fixes

        # Fix header formatting - separate name and contact info
        content = re.sub(r'(WILLIAM\s+RYAN\s+MICOU)\s+(Louisville,\s+KY\s+•)', r'\1\n\2', content)  # Separate name from contact info

        # Fix Professional Summary - join broken sentences
        content = re.sub(r'(including high-volume service desk operations within regulated enterprise environments)\s*\n\s*([.])', r'\1 \2', content)  # Join specific broken sentence
        content = re.sub(r'(delivering sustained results)\s*\n\s*(\([^)]+\)\.)', r'\1 \2', content)  # Join results sentence
        content = re.sub(r'(high-volume service desk operations within regulated enterprise environments)\s*\n\s*([.])', r'\1 \2', content)  # Another pattern

        # Join any other broken sentences in the summary
        content = re.sub(r'([^.!\?\s])\s*\n\s*([A-Z][^\n]*)', r'\1 \2', content)  # Join sentences broken by newlines

        # Fix AI Projects formatting - remove ○ symbols and format properly
        content = re.sub(r'○\s+', '', content)  # Remove all ○ symbols

        # Fix Education & Certifications formatting
        content = re.sub(r'●\s*Certifications\s*\n\s*:\s*([A-Z])', r'● Certifications - \1', content)  # Fix certifications header
        content = re.sub(r'●\s*Education\s*\n\s*:\s*([A-Z])', r'● Education - \1', content)  # Fix education header

        # Add proper spacing between sections
        content = re.sub(r'(PROFESSIONAL\s+SUMMARY)', r'\n\n\1', content)
        content = re.sub(r'(CORE\s+CAPABILITIES)', r'\n\n\1', content)
        content = re.sub(r'(AI\s+PROJECTS)', r'\n\n\1', content)
        content = re.sub(r'(PROFESSIONAL\s+EXPERIENCE)', r'\n\n\1', content)
        content = re.sub(r'(EDUCATION\s+&\s+CERTIFICATIONS)', r'\n\n\1', content)

        # Fix specific issues with AI Projects section
        content = re.sub(r'(●\s+AI\s+Triage\s+Bot[^\n]+)\s+Orchestrated', r'\1\n\nOrchestrated', content)  # Add line break after project header
        content = re.sub(r'(Repository:[^\n]+)\s*(●\s+Job\s+Application\s+Bot)', r'\1\n\n\2', content)  # Add line break before next project

        # More comprehensive fix for AI Projects section
        content = re.sub(r'(●\s+AI\s+Triage\s+Bot[^\n]+)\s+○\s+(Orchestrated[^\.]+\.)\s*○\s+(Applied[^\.]+\.)\s*○\s+(Speciﬁed[^\.]+\.)\s*○\s+(Documented[^\.]+\.)\s*○\s+(Repository[^\n]+)\s*(●\s+Job\s+Application\s+Bot[^\n]+)\s+○\s+(Designed[^\.]+\.)\s*○\s+(Integrated[^\.]+\.)\s*○\s+(Speciﬁed[^\.]+\.)\s*○\s+(Repository[^\n]+)', r'\1\n\n\2\n\3\n\4\n\5\n\6\n\n\7\n\n\8\n\9\n\10\n\11', content)

        # Fix Core Capabilities formatting - separate each capability on its own line
        content = re.sub(r'(●\s*AI Governance:[^●]+)(●\s*IT Service Management:)', r'\1\n\n\2', content)
        content = re.sub(r'(●\s*IT Service Management:[^●]+)(●\s*Technical Skills:)', r'\1\n\n\2', content)

        # Additional fixes for common word splits
        content = re.sub(r'deploy\s+ment', r'deployment', content)  # General fix for "deploy ment" -> "deployment"
        content = re.sub(r'hand\s+led', r'Handled', content)  # Fix "hand led" -> "Handled"
        content = re.sub(r'Saa\s+S', r'SaaS', content)  # Fix "Saa S" -> "SaaS"
        content = re.sub(r'Compu\s+Com', r'CompuCom', content)  # Fix "Compu Com" -> "CompuCom"
        content = re.sub(r'Accu\s+Code', r'AccuCode', content)  # Fix "Accu Code" -> "AccuCode"
        content = re.sub(r'Code\s+Louisville', r'CodeLouisville', content)  # Fix "Code Louisville" -> "CodeLouisville"
        content = re.sub(r'Comp\s+TIA', r'CompTIA', content)  # Fix "Comp TIA" -> "CompTIA"
        content = re.sub(r'Stand\s+ardized', r'standardized', content)  # Fix "Stand ardized" -> "standardized"
        content = re.sub(r'Manage\s+da', r'Managed a', content)  # Fix "Manage da" -> "Managed a"
        content = re.sub(r'Managed([a-z]+)team', r'Managed \1 team', content)  # Fix "Managedateam" -> "Managed a team"
        content = re.sub(r'Manage([a-z]+)team', r'Manage \1 team', content)  # Also handle other patterns

        # More comprehensive fixes for Professional Summary
        content = re.sub(r'(Strategic IT Operations leader with 20\+ years of comprehensive experience)\s*\n\s*(managing complex infrastructure)', r'\1 \2', content)
        content = re.sub(r'(Now specializing in AI governance and service delivery transformation)\s*\n\s*(I am certified in ISO/IEC 42001:2023)', r'\1 \2', content)
        content = re.sub(r'(Proven ability to architect and deploy custom AI solutions)\s*\n\s*(\(e\.g\., ISO-aligned triage)', r'\1 \2', content)

        # Ensure proper line breaks after periods in specific contexts
        content = re.sub(r'([.])\s*\n\s*([A-Z])', r'\1 \2', content)

        # Ensure no empty lines have whitespace
        content = re.sub(r'^\s+$', '', content, flags=re.MULTILINE)

        # Additional comprehensive fixes for the specific formatting issues
        # Fix the specific issue where "environments ." is split across lines
        content = re.sub(r'(regulated enterprise environments)\s*\n\s*([.])', r'\1 \2', content)

        # Fix line breaks in the middle of sentences in Professional Summary
        content = re.sub(r'(including high-volume service desk operations within regulated enterprise environments)\s*\n\s*([.])', r'\1 \2', content)

        # Fix the specific "99% Uptime, 50% reduction" issue
        content = re.sub(r'(sustained results\s*)\n\s*(\([^)]+\)\.)', r'\1 \2', content)

        # Fix Core Capabilities formatting - separate each capability with proper spacing
        content = re.sub(r'(●\s*AI Governance:[^•\n]+)●\s*(IT Service Management:)', r'\1\n\n● \2', content)
        content = re.sub(r'(●\s*IT Service Management:[^•\n]+)●\s*(Technical Skills:)', r'\1\n\n● \2', content)

        # More comprehensive fix for AI Projects formatting
        content = re.sub(r'(●\s+Job\s+Application\s+Bot[^\n]+)\s+○\s+(Designed)', r'\1\n\n○ \2', content)  # Add line break before second project

        # Fix specific AI Projects content formatting
        content = re.sub(r'(Repository:[^\n]+)\s*●\s*', r'\1\n\n● ', content)  # Add line break before next project

        # Ensure each project detail is on its own line
        content = re.sub(r'([.])\s*\n\s*(Orchestrated|Applied|Speciﬁed|Documented|Designed|Integrated)', r'\1\n\2', content)  # Add line breaks after periods in AI projects

        # More specific fixes for the current output
        content = re.sub(r'Orchestrated this proof-of-concept ticket classiﬁcation system using Google Gemini 2.5 Flash\s*\.\s*\n\s*○', r'Orchestrated this proof-of-concept ticket classiﬁcation system using Google Gemini 2.5 Flash.\n\n', content)  # Fix AI project formatting

        # Fix the specific issue with "Applied governance controls" appearing on same line as period
        content = re.sub(r'Google Gemini 2.5 Flash\s*\.\s*\n\s*○\s+Applied', r'Google Gemini 2.5 Flash.\n\nApplied', content)  # Fix specific AI project line break issue

        # Additional comprehensive fixes for header section
        content = re.sub(r'(WILLIAM\s+RYAN\s+MICOU\s+Louisville,\s+KY)', r'WILLIAM RYAN MICOU\nLouisville, KY', content)  # Ensure header is properly separated

        # Fix specific professional summary formatting
        content = re.sub(r'(including high-volume service desk operations within regulated enterprise environments)\s*\.\s*\n', r'\1. ', content)  # Fix "environments ." issue

        # Fix AI Projects section to ensure proper line breaks
        content = re.sub(r'(●\s+AI\s+Triage\s+Bot[^\n]+)\s+Orchestrated', r'\1\n\nOrchestrated', content)  # Ensure project header has proper line break
        content = re.sub(r'(Repository:[^\n]+)\s*(●\s+Job\s+Application\s+Bot)', r'\1\n\n\2', content)  # Ensure separation between projects

        # Additional fix to ensure proper paragraph formatting
        content = re.sub(r'([.!?])\s*\n\s*([A-Z])', r'\1 \2', content)  # Join sentences that were broken by newlines

        # Ensure proper spacing in AI projects
        content = re.sub(r'(Orchestrated[^.]+\.)\s*\n\s*(Applied)', r'\1\n\2', content)  # Ensure proper line breaks in AI projects
        content = re.sub(r'(Applied[^.]+\.)\s*\n\s*(Speciﬁed)', r'\1\n\2', content)  # Ensure proper line breaks in AI projects
        content = re.sub(r'(Speciﬁed[^.]+\.)\s*\n\s*(Documented)', r'\1\n\2', content)  # Ensure proper line breaks in AI projects
        content = re.sub(r'(Documented[^.]+\.)\s*\n\s*(Repository)', r'\1\n\2', content)  # Ensure proper line breaks in AI projects

        self.resume_preview.delete('1.0', tk.END)

        # Add content with improved visual formatting
        lines = content.split('\n')

        # Define resume section headers that should be on separate lines
        section_headers = ['summary', 'experience', 'education', 'skills', 'projects', 'certifications', 
                         'professional summary', 'work experience', 'professional experience',
                         'technical skills', 'core capabilities', 'ai projects',
                         'professional experience', 'education & certifications',
                         'operational summary', 'governance specialist', 'technical operations',
                         'network infrastructure', 'service desk analyst', 'principal consultant']

        # Define contact information patterns to identify the contact block
        contact_patterns = [r'([A-Z][a-z]+\s+[A-Z][a-z]+\s+[A-Z][a-z]+)',  # Name pattern like "First Middle Last"
                          r'([A-Z][a-z]+\s+[A-Z][a-z]+)',  # Name pattern like "First Last"
                          r'.*Louisville.*KY.*',  # Location
                          r'.*\(\d{3}\).*\d{3}.*\d{4}.*',  # Phone number
                          r'.*@.*\.com',  # Email
                          r'linkedin\.com/in/']  # LinkedIn URL

        for i, line in enumerate(lines):
            line = line.strip()
            if not line:
                continue

            # Identify and highlight section headers
            is_header = any(header in line.lower() for header in section_headers) or \
                      (line.strip().upper() == line.strip() and len(line.strip()) < 50 and \
                       not line.strip().endswith('.') and len(line.strip()) > 0)

            # Check if this looks like a job entry (contains years/dates and company format)
            is_job_entry = (any(char.isdigit() for char in line) and ('–' in line or '-' in line or '202' in line or '201' in line)) and \
                     ('|' in line or '—' in line) and \
                     not line.startswith(('●', '○', '§', '•', '-', '—', '|', '• '))  # Job entries typically have company format like "Company — Location | Years" and don't start with bullets

            # Check if this starts with special characters (bullets, etc.)
            is_list_item = line.startswith(('●', '○', '§', '•', '-', '—', '|', '• '))

            # Check if this is part of contact information
            is_contact_info = any(re.search(pattern, line, re.IGNORECASE) for pattern in contact_patterns)

            # Add extra spacing before headers, job entries, list items, and contact info for better visual separation
            if (is_header or is_job_entry or is_list_item or is_contact_info) and i > 0:  # Don't add before the very first line
                self.resume_preview.insert(tk.END, '\n')  # Add blank line before header

            # Format headers as bold
            start_pos = self.resume_preview.index(tk.END)
            self.resume_preview.insert(tk.END, line + '\n')
            end_pos = self.resume_preview.index(tk.END + '-1c')

            if is_header:
                self.resume_preview.tag_add('header', start_pos, end_pos)
            elif is_contact_info:
                self.resume_preview.tag_add('contact', start_pos, end_pos)
            elif is_list_item:
                self.resume_preview.tag_add('list_item', start_pos, end_pos)
            else:
                self.resume_preview.tag_add('normal', start_pos, end_pos)

        # Configure header tags to make them stand out more clearly
        self.resume_preview.tag_config('header', font=('Arial', 12, 'bold'), foreground='darkblue', background='#f0f8ff', spacing1=12, spacing3=12, lmargin1=10, lmargin2=10)

        # Configure contact info to stand out
        self.resume_preview.tag_config('contact', font=('Arial', 11, 'bold'), foreground='darkgreen', background='#f5fff0')

        # Configure normal text
        self.resume_preview.tag_config('normal', font=('Arial', 10), lmargin1=5, lmargin2=5)

        # Configure list items with smaller, more professional bullet points
        self.resume_preview.tag_config('list_item', font=('Arial', 10), foreground='black', lmargin1=20, lmargin2=20)

        # Add padding around the content
        self.resume_preview.configure(padx=20, pady=20, wrap=tk.WORD)
    def upload_resume(self):
        """Upload a new resume file"""
        file_path = filedialog.askopenfilename(
            title="Select Resume File",
            filetypes=[
                ("PDF files", "*.pdf"),
                ("Text files", "*.txt"),
                ("Word files", "*.docx"),
                ("All files", "*.*")
            ]
        )
        
        if not file_path:
            return
        
        try:
            # Get file name
            name = Path(file_path).stem
            
            # Handle PDF files
            if file_path.lower().endswith('.pdf'):
                try:
                    import pypdf
                    with open(file_path, 'rb') as pdf_file:
                        pdf_reader = pypdf.PdfReader(pdf_file)
                        text_content = ""
                        for page in pdf_reader.pages:
                            text_content += page.extract_text() + "\n"
                    
                    # Normalize text to fix common PDF extraction issues
                    # Remove excessive line breaks and fix word splits
                    # First, fix common word splits across lines
                    text_content = re.sub(r'([a-zA-Z])-\n([a-zA-Z])', r'\1\2', text_content)  # Join hyphenated words
                    # Fix names that might be split into individual letters
                    text_content = re.sub(r'([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])', r'\1\2\3\4\5\6\7', text_content)  # Fix 7-letter names
                    text_content = re.sub(r'([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])', r'\1\2\3\4\5\6', text_content)  # Fix 6-letter names like WILLIAM
                    text_content = re.sub(r'\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n', r'\1\2\3\4\5\n', text_content)  # Fix 5-letter names
                    text_content = re.sub(r'\n([A-Z])\n([A-Z])\n([A-Z])\n([A-Z])\n', r'\1\2\3\4\n', text_content)  # Fix 4-letter names
                    text_content = re.sub(r'\n([A-Z])\n([A-Z])\n([A-Z])\n', r'\1\2\3\n', text_content)  # Fix 3-letter names
                    text_content = re.sub(r'\n([A-Z])\n([A-Z])\n', r'\1\2\n', text_content)  # Fix 2-letter names
                    
                    # Also fix potential spaces inserted in the middle of names and URLs
                    text_content = re.sub(r'(WILL)\s+(IAM)', r'WILLIAM', text_content)  # Fix WILL I AM
                    text_content = re.sub(r'(WILLI)\s+(AM)', r'WILLIAM', text_content)  # Fix WILLI AM
                    text_content = re.sub(r'(RYA)\s+(N)', r'RYAN', text_content)  # Fix RYA N
                    # Fix LinkedIn URL that might be split
                    text_content = re.sub(r'linkedin\.com/in/r\s+yanmicou', r'linkedin.com/in/ryanmicou', text_content)  # Fix split LinkedIn URL
                    text_content = re.sub(r'linkedin\.com/in/(\w)\s+(\w+)', r'linkedin.com/in/\1\2', text_content)  # Fix general LinkedIn URL splits
                    
                    # Improve resume formatting by intelligently handling line breaks
                    # First, handle phone numbers that might be split
                    text_content = re.sub(r'(\(\d{3}\))\s*\n\s*(\d{3})', r'\1 \2', text_content)  # Fix phone: (502)\n777 -> (502) 777
                    text_content = re.sub(r'(\d{3})\s*\n\s*(\d{3})\s*\n\s*(\d{4})', r'\1-\2-\3', text_content)  # Fix phone: 502\n777\n7526 -> 502-777-7526
                    
                    # Handle email addresses that might be split
                    text_content = re.sub(r'(\w+)\s*\n\s*(@)\s*\n\s*(\w+)', r'\1\2\3', text_content)  # Fix email splits
                    text_content = re.sub(r'(\w+@\w+)\s*\n\s*(\w+\.\w+)', r'\1.\2', text_content)  # Fix email domain splits
                    
                    # Improved approach: First do all word split fixes, then reconstruct paragraphs
                    # This ensures that fixes like 'cust om' -> 'custom' happen before paragraph reconstruction
                    
                    # Fix specific known word splits that are common in PDF extraction
                    text_content = re.sub(r'Oper\s+ations', r'Operations', text_content)  # Fix "Oper ations"
                    text_content = re.sub(r'compr\s+ehensiv\s+e', r'comprehensive', text_content)  # Fix "compr ehensiv e"
                    text_content = re.sub(r'envir\s+onments', r'environments', text_content)  # Fix "envir onments"
                    text_content = re.sub(r'deliv\s+ery', r'delivery', text_content)  # Fix "deliv ery"
                    text_content = re.sub(r'procedur\s+es', r'procedures', text_content)  # Fix "procedur es"
                    text_content = re.sub(r'work\s+ﬂow', r'workflow', text_content)  # Fix "workﬂow" with special character
                    text_content = re.sub(r'conﬁgurations', r'configurations', text_content)  # Fix special character 'ﬁ'
                    text_content = re.sub(r'certiﬁed', r'certified', text_content)  # Fix special character 'ﬁ'
                    text_content = re.sub(r'certiﬁcations', r'certifications', text_content)  # Fix special character 'ﬁ'
                    
                    # Fix common concatenated words that appear in PDF extraction
                    text_content = re.sub(r'Manage([a-z]+)team', r'Manage \1 team', text_content)  # Fix "Managedateam"
                    text_content = re.sub(r'aregulated', r'a regulated', text_content)  # Fix "aregulated"
                    text_content = re.sub(r'acentralized', r'a centralized', text_content)  # Fix "acentralized"
                    
                    # Fix other common concatenated words
                    text_content = re.sub(r'deploy([a-z]+)om', r'deploy \1 om', text_content)  # Fix "deploycust om" -> "deploy cust om"
                    
                    # Fix common patterns where spaces were incorrectly inserted in the middle of words
                    text_content = re.sub(r'(\w{2,})-\s+(\w{2,})', r'\1-\2', text_content)  # Fix "high-v olume" -> "high-volume"
                    text_content = re.sub(r'(\w{2,})\s+([a-z])\s+(\w{2,})', r'\1\2\3', text_content)  # Fix "oper ations" -> "operations"
                    
                    # Fix specific issues from current output
                    text_content = re.sub(r'cust\s+om', r'custom', text_content)  # Fix "cust om" -> "custom"
                    text_content = re.sub(r'Manage\s+da', r'Managed a', text_content)  # Fix "Manage da" -> "Managed a"
                    
                    # Handle general case of single character splits within words
                    text_content = re.sub(r'(\w{3,})\s+(\w)\s+(\w{3,})', r'\1\2\3', text_content)  # Fix word-char-word pattern like "compr e hensive"
                    
                    # Fix any remaining two-word concatenations that should be separated
                    text_content = re.sub(r'([a-z])([A-Z])', r'\1 \2', text_content)  # Insert space between lowercase and uppercase: 'deliveryProven' -> 'delivery Proven'
                    
                    # Final cleanup: fix any remaining obvious word splits that we can identify
                    text_content = text_content.replace('aregulated', 'a regulated')  # Fix "aregulated"
                    text_content = text_content.replace('acentralized', 'a centralized')  # Fix "acentralized"
                    text_content = text_content.replace('deploycust om', 'deploy cust om')  # Fix "deploycust om"
                    text_content = text_content.replace('Saa S', 'SaaS')  # Fix "Saa S"
                    text_content = text_content.replace('Compu Com', 'CompuCom')  # Fix "Compu Com"
                    text_content = text_content.replace('Accu Code', 'AccuCode')  # Fix "Accu Code"
                    text_content = text_content.replace('Code Louisville', 'CodeLouisville')  # Fix "Code Louisville"
                    text_content = text_content.replace('Comp TIA', 'CompTIA')  # Fix "Comp TIA"
                    
                    # Additional fixes for remaining word splits
                    text_content = re.sub(r'infrastructur\s+es', r'infrastructure', text_content)
                    text_content = re.sub(r'high-v\s+olume', r'high-volume', text_content)
                    text_content = re.sub(r'oper\s+ations', r'operations', text_content)
                    text_content = re.sub(r'oper\s+ational', r'operational', text_content)
                    text_content = re.sub(r'high-le\s+verage', r'high-leverage', text_content)
                    text_content = re.sub(r'oppor\s+tunities', r'opportunities', text_content)
                    text_content = re.sub(r'deliv\s+ering', r'delivering', text_content)
                    text_content = re.sub(r'time-t\s+o-mill', r'time-to-mill', text_content)
                    text_content = re.sub(r'workﬂow', r'workflow', text_content)  # Fix special character
                    text_content = re.sub(r'Py\s+Installer', r'PyInstaller', text_content)
                    text_content = re.sub(r'ina\s+regulated', r'in a regulated', text_content)
                    text_content = re.sub(r'Createda', r'Created a', text_content)
                    
                    # Fix additional word splits seen in the current output
                    text_content = re.sub(r'exper\s+tise', r'expertise', text_content)  # Fix "exper tise"
                    text_content = re.sub(r'CAP\s+ABILI\s+TIES', r'CAPABILITIES', text_content)  # Fix "CAP ABILI TIES"
                    text_content = re.sub(r'PROJEC\s+TS', r'PROJECTS', text_content)  # Fix "PROJEC TS"
                    text_content = re.sub(r'certiﬁ\s+cations', r'certifications', text_content)  # Fix "certiﬁ cations" with special character
                    text_content = re.sub(r'Governance\s+Pro\s+jects', r'Governance Projects', text_content)  # Fix "Governance Projects" splits
                    
                    # Fix specific concatenated words that are still causing issues
                    text_content = re.sub(r'deploy([a-z]+)\s+([a-z]+)', r'deploy \1 \2', text_content)  # Fix "deploycustomAI" -> "deploy custom AI"
                    text_content = re.sub(r'([a-z])([A-Z])', r'\1 \2', text_content)  # Add space between lowercase and uppercase: 'leverageDeep' -> 'leverage Deep'
                    
                    # Additional specific fixes for remaining issues
                    text_content = re.sub(r'stand\s+ardized', r'standardized', text_content)  # Fix "stand ardized" -> "standardized" (lowercase version)
                    
                    # Fix more concatenated words
                    text_content = re.sub(r'and\s*([a-z])', r'and \1', text_content)  # Ensure space after 'and'
                    
                    # Fix specific remaining word splits
                    text_content = re.sub(r'Saa\s+S', r'SaaS', text_content)  # Fix "Saa S" -> "SaaS"
                    text_content = re.sub(r'Compu\s+Com', r'CompuCom', text_content)  # Fix "Compu Com" -> "CompuCom"
                    text_content = re.sub(r'Accu\s+Code', r'AccuCode', text_content)  # Fix "Accu Code" -> "AccuCode"
                    text_content = re.sub(r'Code\s+Louisville', r'CodeLouisville', text_content)  # Fix "Code Louisville" -> "CodeLouisville"
                    text_content = re.sub(r'Comp\s+TIA', r'CompTIA', text_content)  # Fix "Comp TIA" -> "CompTIA"
                    text_content = re.sub(r'deploy\s+ment\s+workflow', r'deployment workflow', text_content)  # Fix "deploy ment workflow" -> "deployment workflow"
                    text_content = re.sub(r'deploy\s+ment\s+time', r'deployment time', text_content)  # Fix "deploy ment time" -> "deployment time"
                    text_content = re.sub(r'deploy\s+ment', r'deployment', text_content)  # General fix for "deploy ment" -> "deployment"
                    text_content = re.sub(r'Py\s+Installer', r'PyInstaller', text_content)  # Already handled but adding here too
                    text_content = re.sub(r'hand\s+led', r'Handled', text_content)  # Fix "hand led" -> "Handled" (capitalized since it starts a sentence)
                    text_content = re.sub(r'Hand\s+led', r'Handled', text_content)  # Also handle capitalized version
                    text_content = re.sub(r'Hand\s+led\s+technical', r'Handled technical', text_content)  # Specific fix for "Hand led technical" -> "Handled technical"
                    text_content = re.sub(r'Stand\s+ardized', r'standardized', text_content)  # Fix "Stand ardized" -> "standardized"
                    text_content = re.sub(r'Manage\s+da', r'Managed a', text_content)  # Fix "Manage da" -> "Managed a"
                    text_content = re.sub(r'Managed([a-z]+)team', r'Managed \1 team', text_content)  # Fix "Managedateam" -> "Managed a team"
                    text_content = re.sub(r'Manage([a-z]+)team', r'Manage \1 team', text_content)  # Also handle other patterns
                    
                    # Fix remaining 'deploycustom' type issues - need to add space between 'deploy' and the following word
                    text_content = re.sub(r'(deploy)([a-z]+)', r'\1 \2', text_content)  # Fix "deploycustom" -> "deploy custom"
                                        
                    text_content = re.sub(r'\s+\s+', ' ', text_content)  # Replace multiple spaces with single space
                                        
                    # Add clear section breaks after headers and other section markers
                    # This ensures proper visual separation in the saved text
                    for header in ['PROFESSIONAL SUMMARY', 'CORE CAPABILITIES', 'AI PROJECTS', 'PROFESSIONAL EXPERIENCE', 'EDUCATION & CERTIFICATIONS']:
                        text_content = text_content.replace(f'{header}', f'\n\n{header}\n')
                                        
                    # Additional fixes before paragraph reconstruction
                    # Fix specific formatting issues
                    text_content = re.sub(r'(including high-volume service desk operations within regulated enterprise environments)\s*\n\s*([.])', r'\1 \2', text_content)  # Join specific broken sentence
                    text_content = re.sub(r'(delivering sustained results)\s*\n\s*(\([^)]+\)\.)', r'\1 \2', text_content)  # Join results sentence
                    text_content = re.sub(r'([.])\s*\n\s*([A-Z])', r'\1 \2', text_content)  # Join sentences broken by newlines
                                        
                    # Remove ○ symbols before paragraph reconstruction
                    text_content = re.sub(r'○\s+', '', text_content)  # Remove all ○ symbols
                                        
                    # Fix header formatting - separate name and contact info
                    text_content = re.sub(r'(WILLIAM\s+RYAN\s+MICOU)\s+(Louisville,\s+KY\s+•)', r'\1\n\2', text_content)  # Separate name from contact info
                                        
                    # Additional comprehensive fixes for header section
                    text_content = re.sub(r'(WILLIAM\s+RYAN\s+MICOU\s+Louisville,\s+KY)', r'WILLIAM RYAN MICOU\nLouisville, KY', text_content)  # Ensure header is properly separated
                                        
                    # Now do the paragraph reconstruction after all word fixes
                    lines = text_content.split('\n')
                    processed_lines = []
                    i = 0
                                        
                    # Define resume section headers that should be on separate lines
                    section_headers = ['summary', 'experience', 'education', 'skills', 'projects', 'certifications', 
                                     'professional summary', 'work experience', 'professional experience',
                                     'technical skills', 'core capabilities', 'ai projects',
                                     'professional experience', 'education & certifications',
                                     'operational summary', 'governance specialist', 'technical operations',
                                     'network infrastructure', 'service desk analyst', 'principal consultant']
                                        
                    while i < len(lines):
                        current_line = lines[i].strip()
                        if not current_line:
                            processed_lines.append('')  # Preserve empty lines
                            i += 1
                            continue
                                            
                        # Check if this line is a section header
                        is_section_header = any(header in current_line.lower() for header in section_headers) or \
                                          (current_line.isupper() and len(current_line) <= 50 and len(current_line) > 0 and not current_line.endswith('.'))  # Likely a section header if all caps, short and doesn't end with period
                                            
                        # Check if this line is a job entry (contains years and company format)
                        is_job_entry = (any(char.isdigit() for char in current_line) and ('–' in current_line or '-' in current_line)) and \
                                     ('|' in current_line or '—' in current_line or '–' in current_line) and \
                                     not current_line.startswith(('●', '○', '§', '•', '-', '—', '|'))  # Job entries typically have company format like "Company — Location | Years" and don't start with bullets
                                            
                        # Check if this line starts with special characters (bullets, etc.)
                        is_list_item = current_line.startswith(('●', '○', '§', '•', '-', '—', '|'))
                                            
                        # Check if this is part of contact information
                        contact_patterns = [r'([A-Z][a-z]+\s+[A-Z][a-z]+\s+[A-Z][a-z]+)',  # Name pattern like "First Middle Last"
                                          r'([A-Z][a-z]+\s+[A-Z][a-z]+)',  # Name pattern like "First Last"
                                          r'.*Louisville.*KY.*',  # Location
                                          r'.*\(\d{3}\).*\d{3}.*\d{4}.*',  # Phone number
                                          r'.*@.*\.com',  # Email
                                          r'linkedin\.com/in/']  # LinkedIn URL
                        is_contact_info = any(re.search(pattern, current_line, re.IGNORECASE) for pattern in contact_patterns)
                                            
                        if is_section_header or is_job_entry or is_list_item or is_contact_info:
                            # These should remain on separate lines
                            processed_lines.append(current_line)
                            i += 1
                        else:
                            # Only join this line with the next if the next line is likely a continuation
                            # (short line that might be a sentence break)
                            paragraph = current_line
                            i += 1
                                                
                            # Check if next line is a continuation of this paragraph
                            # Only join if it's a short line that looks like a sentence break
                            while i < len(lines):
                                next_line = lines[i].strip()
                                                    
                                if not next_line:
                                    # Empty line means end of paragraph
                                    break
                                                    
                                # Check if next line should start a new paragraph
                                next_is_header = any(header in next_line.lower() for header in section_headers) or \
                                              (next_line.isupper() and len(next_line) <= 50 and len(next_line) > 0 and not next_line.endswith('.'))
                                next_is_job = (any(char.isdigit() for char in next_line) and ('–' in next_line or '-' in next_line)) and \
                                            ('|' in next_line or '—' in next_line) and \
                                            not next_line.startswith(('●', '○', '§', '•', '-', '—', '|'))  # Job entries typically have company format
                                next_is_list = next_line.startswith(('●', '○', '§', '•', '-', '—', '|'))
                                next_is_contact = any(re.search(pattern, next_line, re.IGNORECASE) for pattern in contact_patterns)
                                                    
                                if next_is_header or next_is_job or next_is_list or next_is_contact:
                                    break  # Start a new paragraph
                                                    
                                # Only join if the current paragraph is likely incomplete and next line is not a special type
                                # Don't join if current paragraph ends with sentence punctuation OR next line is header/job/list/contact
                                if (not paragraph.endswith(('.', '!', '?')) and 
                                    not next_is_header and not next_is_job and not next_is_list and not next_is_contact and
                                    (len(next_line) < 10 or next_line.startswith(('●', '○', '§', '•', '-', '—', '|')))):
                                    # Only join if current line doesn't end with sentence punctuation
                                    # and next line is very short OR is a list item, and next line is not a special type
                                    paragraph += ' ' + next_line
                                else:
                                    # Otherwise, treat as separate lines
                                    break
                                                    
                                i += 1
                                                
                            processed_lines.append(paragraph)
                                        
                    text_content = '\n'.join(processed_lines)
                                        
                    
                                        
                    # Ensure proper spacing around job entries (lines with dates)
                    text_content = re.sub(r'(\d{4})–(\d{4}|Present)', r'\1–\2\n', text_content)  # Add line break after date ranges
                                        
                    # Remove extra newlines that might interfere with paragraph reconstruction
                    # But preserve the newlines that separate actual sections
                    text_content = re.sub(r'\n\s*\n\s*\n+', '\n\n', text_content)  # Reduce multiple blank lines to 2
                                        
                    # Additional fix: Ensure job entries are properly separated from previous content
                    # This handles cases where a line ending with punctuation is followed by a job entry
                    text_content = re.sub(r'(\.)\s*(\w+\s+\w+\s+\|\s+[^[\n]+\s+[—–]\s+[^[\n]+\s+\|\s+\d{4}[––]\d{4})', r'\1\n\n\2', text_content)  # Separate periods followed by job entries like "Company | Location — Years"
                    text_content = re.sub(r'(\.)\s*([^\n]*\|[^\n]*[—–][^\n]*\|[^[\n]*\d{4}[––]\d{4})', r'\1\n\n\2', text_content)  # More general pattern for job entries after periods
                                        
                    # Even more specific fix for the exact pattern seen in the resume
                    text_content = re.sub(r'(\w+\.)\s+(\w+\s+\w+\s+\|\s+\w+\s+—\s+\w+,\s+KY\s+\|\s+\d{4}–\d{4})', r'\1\n\n\2', text_content)  # Fix specific pattern like "time. Network Infrastructure Architect | AccuCode — Louisville, KY | 2017–2018"
                    
                    # Save as text file
                    txt_path = OUTPUT_PATH / f"{name}.txt"
                    with open(txt_path, 'w', encoding='utf-8') as f:
                        f.write(text_content)
                    
                    file_path = str(txt_path)
                    
                    # ADDED: Warn about formatting loss
                    self._log_message(
                        f"PDF processed: {name} - extracted {len(text_content)} chars. "
                        f"Note: Formatting will be simplified in preview",
                        "info"
                    )
                except Exception as e:
                    self._log_message(f"PDF processing error: {e}", "error")
                    return
            
            # Add to database and set as active
            self.resume_model.add_resume(file_path, name, is_active=True)
            self._refresh_resume_list()
            # A newly uploaded resume becomes active, so the stored match no longer applies
            self._invalidate_match()
            
            # Load the preview with the processed content
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                    
                    self._render_resume_preview(content)
                        
            except Exception as e:
                self._log_message(f"Error loading resume preview after upload: {e}", "error")
            
            self._log_message(f"Resume uploaded successfully: {name} (set as active)", "info")
            
        except Exception as e:
            self._log_message(f"Error uploading resume: {e}", "error")

    def delete_selected_resume(self):
        """Delete the selected resume"""
        if not self.selected_resume_path:
            messagebox.showwarning("Warning", "Please select a resume to delete")
            return

        # Confirm deletion
        if not messagebox.askyesno("Confirm Delete", "Are you sure you want to delete this resume?"):
            return

        try:
            # Delete from database
            self.resume_model.delete_resume_by_path(self.selected_resume_path)
            self.selected_resume_path = None
            self._selected_resume_name = None

            # Refresh list
            self._refresh_resume_list()
            self.resume_preview.delete('1.0', tk.END)

            self._log_message("Resume deleted successfully", "info")

        except Exception as e:
            self._log_message(f"Error deleting resume: {e}", "error")

    def set_active_resume(self):
        """Set the selected resume as active"""
        if not self.selected_resume_path:
            messagebox.showwarning("Warning", "Please select a resume to set as active")
            return

        try:
            # Set as active in database
            self.resume_model.set_active_resume_by_path(self.selected_resume_path)

            # A different active resume means the stored match no longer applies
            self._invalidate_match()

            # Refresh list
            self._refresh_resume_list()

            self._log_message(f"Active resume set to: {self._selected_resume_name}", "info")

        except Exception as e:
            self._log_message(f"Error setting active resume: {e}", "error")

    def _load_selected_resume(self):
        """Load the currently active resume"""
        try:
            active_resume = self.resume_model.get_active_resume()
            if not active_resume:
                self._log_message("No active resume found. Please upload a resume first.", "error")
                return None
            
            resume_path = active_resume['file_path']
            
            with open(resume_path, 'r', encoding='utf-8') as f:
                return f.read()
                
        except Exception as e:
            self._log_message(f"Error loading resume: {e}", "error")
            return None

    def _build_prompts_view(self, view):
        """Prompts: template editor, the five variables, examples. Picking
        happens in New Application, not here."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=1)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "Prompts",
                         "Custom prompt templates for tailoring. A selected prompt replaces the role template for that run.")

        body = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        body.grid(row=1, column=0, sticky="nsew", padx=16, pady=(12, 12))
        body.grid_columnconfigure(0, weight=2)
        body.grid_columnconfigure(1, weight=3)
        body.grid_rowconfigure(0, weight=1)

        left_card = ctk.CTkScrollableFrame(body, fg_color=CARD_BG, corner_radius=10,
                                           border_width=1, border_color=CARD_BORDER)
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ctk.CTkLabel(left_card, text="Available variables", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(left_card, text="These fill in from the job and resume.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").pack(
                         anchor="w", padx=16)
        for variable, desc in [
                ("{{ job_title }}", "Job title from the posting"),
                ("{{ company_name }}", "Company from the posting"),
                ("{{ role_level }}", "Standard, Senior, Lead, Principal"),
                ("{{ job_description }}", "Full job description text"),
                ("{{ resume_text }}", "Full active resume text")]:
            chip = ctk.CTkFrame(left_card, fg_color=PAGE_BG, corner_radius=10,
                                border_width=1, border_color=CARD_BORDER)
            chip.pack(fill="x", padx=16, pady=(8, 0))
            ctk.CTkLabel(chip, text=variable, font=self._font_mono,
                         text_color=INK, anchor="w").pack(anchor="w", padx=12, pady=(8, 0))
            ctk.CTkLabel(chip, text=desc, font=self._font_small,
                         text_color=MUTED_TEXT, anchor="w").pack(anchor="w", padx=12, pady=(0, 8))
        ctk.CTkLabel(left_card, text="Examples", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(16, 0))
        ctk.CTkLabel(left_card, text="Load Example opens the saved example templates. Start from one, edit it, then save it under your own name.",
                     font=self._font_small, text_color=BODY_TEXT, anchor="w",
                     wraplength=250, justify="left").pack(anchor="w", padx=16, pady=(4, 0))
        ctk.CTkLabel(left_card, text="Standard template: prompts/system/system.txt.j2\nSenior template: prompts/system/senior.txt.j2",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=250, justify="left").pack(anchor="w", padx=16, pady=(6, 0))
        ctk.CTkLabel(left_card, text="Preview Variables shows the template with sample values filled in, before anything is sent.",
                     font=self._font_small, text_color=BODY_TEXT, anchor="w",
                     wraplength=250, justify="left").pack(anchor="w", padx=16, pady=(6, 0))
        note = ctk.CTkFrame(left_card, fg_color=AMBER_BG, corner_radius=10)
        note.pack(fill="x", padx=16, pady=(14, 14))
        ctk.CTkLabel(note, text="Where prompts get picked",
                     font=self._font_button_small, text_color=AMBER_TEXT, anchor="w").pack(
                         anchor="w", padx=12, pady=(10, 0))
        ctk.CTkLabel(note, text="Picking happens in New Application, not here. This view only edits and saves templates.",
                     font=self._font_small, text_color=AMBER_TEXT, anchor="w",
                     wraplength=250, justify="left").pack(anchor="w", padx=12, pady=(2, 10))

        right_card = self._card(body)
        right_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(3, weight=1)
        ctk.CTkLabel(right_card, text="Prompt name", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w",
                                                      padx=16, pady=(14, 0))
        self.prompt_name_entry = ctk.CTkEntry(right_card, font=self._font_body, fg_color=CARD_BG,
                                              border_width=1, border_color=ENTRY_BORDER,
                                              corner_radius=8, height=36)
        self.prompt_name_entry.grid(row=1, column=0, sticky="ew", padx=16, pady=(4, 0))
        self.prompt_name_entry.insert(0, "my_custom_prompt")
        ctk.CTkLabel(right_card, text="Prompt template", font=self._font_button_small,
                     text_color=INK, anchor="w").grid(row=2, column=0, sticky="w",
                                                      padx=16, pady=(10, 0))
        self.prompt_text = ctk.CTkTextbox(right_card, wrap="word", font=self._font_mono,
                                          fg_color=CARD_BG, border_width=1,
                                          border_color=ENTRY_BORDER, corner_radius=8)
        self.prompt_text.grid(row=3, column=0, sticky="nsew", padx=16, pady=(4, 0))

        # Load default template
        try:
            with open("prompts/user/custom_template.txt.j2", "r") as f:
                self.prompt_text.insert("1.0", f.read())
        except FileNotFoundError:
            default_template = """# Custom Resume Tailoring Prompt Template
# Available variables: {{ role_level }}, {{ company_name }}, {{ job_title }}, {{ job_description }}, {{ resume_text }}

You are an expert resume tailor specializing in {{ role_level }} positions for {{ company_name }}.

TASK: Tailor the following resume for the {{ job_title }} role.

Original Resume:
{{ resume_text }}

Job Description:
{{ job_title }} at {{ company_name }}
{{ job_description }}

Requirements:
1. Match language to job description keywords
2. Quantify achievements where possible
3. Emphasize relevant certifications and experience
4. Optimize for ATS (Applicant Tracking Systems)
5. Maintain professional tone appropriate for {{ role_level }} level

Output ONLY the tailored resume followed by a cover letter.

Format your response exactly as follows:
[TAILORING_COMPLETE]
[Tailored resume content here]
[COVER LETTER]
[Cover letter content here]
[END_APPLICATION_MATERIALS]
"""
            self.prompt_text.insert("1.0", default_template)

        button_row = ctk.CTkFrame(right_card, fg_color=CARD_BG, corner_radius=0)
        button_row.grid(row=4, column=0, sticky="ew", padx=16, pady=(12, 0))
        button_row.grid_columnconfigure(0, weight=1)
        button_row.grid_columnconfigure(1, weight=1)
        button_row.grid_columnconfigure(2, weight=1)
        self._primary_button(button_row, "Save Prompt", self.save_custom_prompt).grid(
            row=0, column=0, sticky="ew", padx=(0, 4))
        self._outline_button(button_row, "Load Prompt", self.load_custom_prompt).grid(
            row=0, column=1, sticky="ew", padx=4)
        self._outline_button(button_row, "Load Example", self.load_example_prompt).grid(
            row=0, column=2, sticky="ew", padx=(4, 0))
        clear_row = ctk.CTkFrame(right_card, fg_color=CARD_BG, corner_radius=0)
        clear_row.grid(row=5, column=0, sticky="ew", padx=16, pady=(8, 0))
        clear_row.grid_columnconfigure(0, weight=1)
        clear_row.grid_columnconfigure(1, weight=1)
        self._outline_button(clear_row, "Preview Variables", self.preview_variables).grid(
            row=0, column=0, sticky="ew", padx=(0, 4))
        self._outline_button(clear_row, "Clear", self.clear_prompt_editor).grid(
            row=0, column=1, sticky="ew", padx=(4, 0))
        ctk.CTkLabel(right_card, text="Clear empties the editor. It does not delete a saved prompt.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=6, column=0, sticky="w", padx=16, pady=(8, 14))

    def _show_role_help(self):
        """Show the role level definitions. Replaces the old hover tooltip,
        which CustomTkinter composite widgets cannot surface reliably."""
        dialog = ctk.CTkToplevel(self.master)
        dialog.title("Role level definitions")
        dialog.geometry("600x550")
        dialog.transient(self.master)
        dialog.grab_set()
        box = ctk.CTkTextbox(dialog, wrap="word", font=self._font_body,
                             fg_color=CARD_BG, border_width=1,
                             border_color=ENTRY_BORDER, corner_radius=8)
        box.pack(padx=15, pady=(15, 5), fill=tk.BOTH, expand=True)
        box.insert("1.0", ROLE_HELP_TEXT)
        box.configure(state="disabled")
        self._primary_button(dialog, "Close", dialog.destroy).pack(pady=15)
        dialog.wait_window()

    def load_custom_prompt(self):
        """Load custom prompt template using curated dropdown (Golden Rule #5 - Security)"""
        prompts_dir = Path("prompts/user")

        # Verify directory exists
        if not prompts_dir.exists():
            prompts_dir.mkdir(parents=True, exist_ok=True)
            messagebox.showwarning("No Prompts", "No custom prompts found. Created prompts/user/ directory. Please add .txt.j2 files.")
            self._log_message("Prompts directory created but empty", "warning")
            return

        # Get available prompts (no filesystem navigation - Golden Rule #5)
        try:
            available_prompts = [f.name for f in prompts_dir.glob("*.txt.j2")]
        except Exception as e:
            self._log_message(f"Error reading prompts directory: {e}", "error")
            messagebox.showerror("Error", f"Could not read prompts directory: {e}")
            return

        if not available_prompts:
            messagebox.showwarning("No Prompts", "No custom prompts found in prompts/user/. Please add .txt.j2 files.")
            self._log_message("No prompts available in prompts/user/", "warning")
            return

        # Create selection window (curated list - no file dialog)
        selection_window = ctk.CTkToplevel(self.master)
        selection_window.title("Select Custom Prompt")
        selection_window.geometry("400x300")

        ctk.CTkLabel(selection_window, text="Available Prompts:",
                     font=self._font_button_small, text_color=INK).pack(pady=10)

        # Create listbox with available prompts
        listbox = tk.Listbox(selection_window, selectmode=tk.SINGLE, height=10, width=40)
        for prompt in sorted(available_prompts):
            listbox.insert(tk.END, prompt)
        listbox.pack(pady=10, padx=10, fill=tk.BOTH, expand=True)

        # Add selection button
        def select_prompt():
            selection = listbox.curselection()
            if not selection:
                messagebox.showwarning("No Selection", "Please select a prompt.")
                return

            prompt_name = listbox.get(selection[0])
            selection_window.destroy()

            # Load the selected prompt
            try:
                prompt_path = prompts_dir / prompt_name
                with open(prompt_path, 'r', encoding='utf-8') as f:
                    content = f.read()

                self.prompt_name_entry.delete(0, tk.END)
                self.prompt_name_entry.insert(0, prompt_name.replace('.txt.j2', ''))

                self.prompt_text.delete('1.0', tk.END)
                self.prompt_text.insert("1.0", content)

                self._log_message(f"Loaded custom prompt: {prompt_name}", "info")
                messagebox.showinfo("Success", f"Loaded prompt: {prompt_name}")

            except Exception as e:
                self._log_message(f"Load prompt error: {e}", "error")
                messagebox.showerror("Error", f"Failed to load prompt: {e}")

        self._primary_button(selection_window, "Load Selected", select_prompt).pack(pady=10)

    def load_example_prompt(self):
        """Load example prompt templates from system directory"""
        examples_dir = Path("prompts/system")

        # Verify directory exists
        if not examples_dir.exists():
            messagebox.showwarning("No Examples", "System prompt examples not found.")
            return

        # Get available examples
        try:
            available_examples = [f.name for f in examples_dir.glob("*.txt.j2")]
        except Exception as e:
            self._log_message(f"Error reading examples directory: {e}", "error")
            messagebox.showerror("Error", f"Could not read examples directory: {e}")
            return

        if not available_examples:
            messagebox.showwarning("No Examples", "No system prompt examples found.")
            return

        # Create selection window
        selection_window = ctk.CTkToplevel(self.master)
        selection_window.title("Select Example Prompt")
        selection_window.geometry("400x300")

        ctk.CTkLabel(selection_window, text="Available Examples:",
                     font=self._font_button_small, text_color=INK).pack(pady=10)

        # Create listbox with available examples
        listbox = tk.Listbox(selection_window, selectmode=tk.SINGLE, height=10, width=40)
        for example in sorted(available_examples):
            listbox.insert(tk.END, example)
        listbox.pack(pady=10, padx=10, fill=tk.BOTH, expand=True)

        # Add selection button
        def select_example():
            selection = listbox.curselection()
            if not selection:
                messagebox.showwarning("No Selection", "Please select an example.")
                return

            example_name = listbox.get(selection[0])
            selection_window.destroy()

            # Load the selected example
            try:
                example_path = examples_dir / example_name
                with open(example_path, 'r', encoding='utf-8') as f:
                    content = f.read()

                self.prompt_name_entry.delete(0, tk.END)
                self.prompt_name_entry.insert(0, example_name.replace('.txt.j2', ''))

                self.prompt_text.delete('1.0', tk.END)
                self.prompt_text.insert("1.0", content)

                self._log_message(f"Loaded example prompt: {example_name}", "info")
                messagebox.showinfo("Success", f"Loaded example: {example_name}")

            except Exception as e:
                self._log_message(f"Load example error: {e}", "error")
                messagebox.showerror("Error", f"Failed to load example: {e}")

        self._primary_button(selection_window, "Load Selected", select_example).pack(pady=10)

    def preview_variables(self):
        """Preview how variables would be substituted in the current prompt"""
        # Get current prompt content
        prompt_content = self.prompt_text.get('1.0', tk.END)

        # Create preview window
        preview_window = ctk.CTkToplevel(self.master)
        preview_window.title("Variable Preview")
        preview_window.geometry("600x400")

        # Sample values for demonstration
        sample_values = {
            "role_level": "Senior",
            "company_name": "TechCorp Inc.",
            "job_title": "Senior Software Engineer",
            "job_description": "We are looking for an experienced software engineer with 5+ years in Python and cloud technologies...",
            "resume_text": "John Doe\nSenior Software Engineer\nExperienced in Python, AWS, and distributed systems..."
        }

        # Show sample values
        ctk.CTkLabel(preview_window, text="Sample Variable Values:",
                     font=self._font_button_small, text_color=INK).pack(pady=5)

        values_text = ctk.CTkTextbox(preview_window, wrap="word", font=self._font_body,
                                     fg_color=CARD_BG, border_width=1,
                                     border_color=ENTRY_BORDER, corner_radius=8)
        values_display = "\n".join([f"{{{{ {key} }}}} = {value}" for key, value in sample_values.items()])
        values_text.insert("1.0", values_display)
        values_text.pack(pady=5, padx=10, fill=tk.BOTH, expand=True)
        values_text.configure(state="disabled")

        # Show how prompt would look with substitutions
        ctk.CTkLabel(preview_window, text="Prompt with Sample Substitutions:",
                     font=self._font_button_small, text_color=INK).pack(pady=5)

        preview_text = ctk.CTkTextbox(preview_window, wrap="word", font=self._font_body,
                                      fg_color=CARD_BG, border_width=1,
                                      border_color=ENTRY_BORDER, corner_radius=8)
        substituted_content = prompt_content
        for key, value in sample_values.items():
            substituted_content = substituted_content.replace(f"{{{{ {key} }}}}", f"[{value}]")
        preview_text.insert("1.0", substituted_content)
        preview_text.pack(pady=5, padx=10, fill=tk.BOTH, expand=True)
        preview_text.configure(state="disabled")

        ctk.CTkLabel(preview_window, text="Note: Brackets [] indicate where your actual values will be inserted",
                     font=self._font_small, text_color=MUTED_TEXT).pack(pady=5)

    def clear_prompt_editor(self):
        """Clear the prompt editor fields"""
        self.prompt_name_entry.delete(0, tk.END)
        self.prompt_text.delete('1.0', tk.END)
        self._log_message("Cleared prompt editor", "info")
    def validate_prompt_template(self, template_content):
        """Validate that prompt template contains required structure and variables"""
        required_sections = [
            "[TAILORING_COMPLETE]",
            "[COVER LETTER]",
            "[END_APPLICATION_MATERIALS]"
        ]
        
        missing_sections = []
        for section in required_sections:
            if section not in template_content:
                missing_sections.append(section)
        
        if missing_sections:
            return False, f"Missing required sections: {', '.join(missing_sections)}"
        
        return True, "Template is valid"
    def save_custom_prompt(self):
        """Save custom prompt template to file."""
        prompt_name = self.prompt_name_entry.get().strip()
        if not prompt_name.endswith('.txt.j2'):
            prompt_name += '.txt.j2'
        
        if not prompt_name or prompt_name == '.txt.j2':
            messagebox.showerror("Error", "Please enter a valid prompt name.")
            return
        
        template_content = self.prompt_text.get('1.0', tk.END).strip()
        
        # Validate template before saving
        is_valid, validation_message = self.validate_prompt_template(template_content)
        if not is_valid:
            result = messagebox.askyesno(
                "Template Validation Warning", 
                f"{validation_message}\n\nDo you want to save anyway?"
            )
            if not result:
                return
        
        try:
            with open(f"prompts/user/{prompt_name}", 'w') as f:
                f.write(template_content)
            messagebox.showinfo("Success", f"Prompt saved as {prompt_name}")
            self._log_message(f"Custom prompt saved: {prompt_name}", "info")
        except Exception as e:
            messagebox.showerror("Error", f"Failed to save prompt: {e}")
            self._log_message(f"Error saving custom prompt: {e}", "error")
    def _update_import_instructions(self, event=None):
        """Update import instructions based on selected source"""
        source = self.import_source_var.get()
        
        instructions = {
            "Plain Text": "Paste job description text below:",
            "LinkedIn HTML": "Paste the HTML source of the LinkedIn job posting below:\n(Use Ctrl+U or View Source in your browser)",
            "Email Content": "Paste the raw email content below:\n(Include subject line and body)"
        }
        
        self.import_instructions.configure(text=instructions.get(source, instructions["Plain Text"]))
    def _parse_and_import_job(self):
        """Parse imported job content and populate job fields"""
        try:
            # Import the job parser
            from job_parser import parse_linkedin_job_description, parse_email_job_description, parse_plain_text_job_description
            
            # Get content
            content = self.import_text.get('1.0', tk.END).strip()
            if not content:
                messagebox.showwarning("Import Error", "Please paste job content first.")
                return
            
            # Parse based on selected source
            source = self.import_source_var.get()
            
            if source == "LinkedIn HTML":
                job_data = parse_linkedin_job_description(content)
            elif source == "Email Content":
                job_data = parse_email_job_description(content)
            else:  # Plain Text
                job_data = parse_plain_text_job_description(content)
            
            # Switch to Job Management tab and populate fields
            
            # Populate fields
            self.job_title_entry.delete(0, tk.END)
            self.job_title_entry.insert(0, job_data.get('title', ''))
            
            self.company_entry.delete(0, tk.END)
            self.company_entry.insert(0, job_data.get('company', ''))
            
            self.job_desc_text.delete('1.0', tk.END)
            self.job_desc_text.insert('1.0', job_data.get('description', content))
            
            # Imported text is new input, so any stored match is stale
            self._invalidate_match()
            
            # Show success message
            messagebox.showinfo("Import Successful", 
                              f"Job imported successfully!\n\nTitle: {job_data.get('title', 'N/A')}\nCompany: {job_data.get('company', 'N/A')}")
            
            self._log_message(f"Job imported from {source}", "info")
            
        except Exception as e:
            messagebox.showerror("Import Error", f"Failed to parse job content: {str(e)}")
            self._log_message(f"Import error: {e}", "error")
    def _clear_import_fields(self):
        """Clear import fields"""
        self.import_text.delete('1.0', tk.END)
        self._log_message("Cleared import fields", "info")

    def _build_settings_view(self, view):
        """Settings: the threshold slider only. Wording about 80 stays
        neutral. Dark mode is not here yet."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=1)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "Settings",
                         "One setting today: the match threshold that locks and unlocks tailoring.")

        scroll = ctk.CTkScrollableFrame(view, fg_color=PAGE_BG, corner_radius=0,
                                        border_width=0)
        scroll.grid(row=1, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)

        row = ctk.CTkFrame(scroll, fg_color=PAGE_BG, corner_radius=0)
        row.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=1)

        threshold_card = self._card(row)
        threshold_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        ctk.CTkLabel(threshold_card, text="Match threshold", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        self._section_label(threshold_card, "CURRENT THRESHOLD").pack(anchor="w", padx=16, pady=(8, 0))
        value_row = ctk.CTkFrame(threshold_card, fg_color=CARD_BG, corner_radius=0)
        value_row.pack(fill="x", padx=16)
        self.threshold_value_label = ctk.CTkLabel(value_row, text=f"{self.current_threshold}%",
                                                  font=self._font_score, text_color=INK, anchor="w")
        self.threshold_value_label.pack(side="left")
        self._unlocks_label = ctk.CTkLabel(
            value_row, text=f"Tailoring unlocks at {self.current_threshold} or above.",
            font=self._font_small, text_color=MUTED_TEXT, anchor="w")
        self._unlocks_label.pack(side="left", padx=(12, 0), pady=(6, 0))
        self._section_label(threshold_card, "ADJUST THRESHOLD").pack(anchor="w", padx=16, pady=(14, 0))
        self.threshold_slider = ctk.CTkSlider(threshold_card, from_=50, to=95,
                                              number_of_steps=45,
                                              command=self._on_threshold_slider_change,
                                              fg_color=TRACK_BG, progress_color=BLUE,
                                              button_color=CARD_BG, button_hover_color=PAGE_BG,
                                              border_width=2, border_color=BLUE, height=18)
        self.threshold_slider.pack(fill="x", padx=16, pady=(6, 0))
        self.threshold_slider.set(self.current_threshold)
        axis = ctk.CTkFrame(threshold_card, fg_color=CARD_BG, corner_radius=0, height=18)
        axis.pack(fill="x", padx=16)
        axis.pack_propagate(False)
        ctk.CTkLabel(axis, text="50", font=self._font_small,
                     text_color=MUTED_TEXT).place(x=0, y=0, anchor="nw")
        ctk.CTkLabel(axis, text="95", font=self._font_small,
                     text_color=MUTED_TEXT).place(relx=1.0, y=0, anchor="ne")
        self._slider_value_label = ctk.CTkLabel(axis, text=str(self.current_threshold),
                                                font=self._font_button_small, text_color=INK)
        self._slider_value_label.place(relx=(self.current_threshold - 50) / 45.0, y=0, anchor="n")
        ctk.CTkLabel(threshold_card, text="Or enter manually:",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w").pack(
                         anchor="w", padx=16, pady=(10, 0))
        entry_row = ctk.CTkFrame(threshold_card, fg_color=CARD_BG, corner_radius=0)
        entry_row.pack(fill="x", padx=16, pady=(4, 0))
        self.threshold_entry = ctk.CTkEntry(entry_row, width=80, font=self._font_body,
                                            fg_color=CARD_BG, border_width=1,
                                            border_color=ENTRY_BORDER, corner_radius=8, height=36)
        self.threshold_entry.pack(side="left")
        self.threshold_entry.insert(0, str(self.current_threshold))
        ctk.CTkLabel(entry_row, text="%  (50 to 95)", font=self._font_small,
                     text_color=MUTED_TEXT, anchor="w").pack(side="left", padx=(8, 0))
        apply_row = ctk.CTkFrame(threshold_card, fg_color=CARD_BG, corner_radius=0)
        apply_row.pack(fill="x", padx=16, pady=(12, 0))
        self._primary_button(apply_row, "Apply Changes",
                             self._apply_threshold_change).pack(side="left", padx=(0, 4))
        self._outline_button(apply_row, "Reset to Default (80%)",
                             self._reset_threshold_to_default).pack(side="left", padx=(4, 0))
        ctk.CTkLabel(threshold_card, text="Apply saves the setting and applies it to current and future analyses.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w",
                     wraplength=360, justify="left").pack(anchor="w", padx=16, pady=(10, 14))

        gate_card = self._card(row)
        gate_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        ctk.CTkLabel(gate_card, text="How the gate uses it", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(gate_card, text="Score at or above the threshold: tailoring is enabled.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=360, justify="left").pack(anchor="w", padx=16, pady=(8, 0))
        ctk.CTkLabel(gate_card, text="Score below the threshold: tailoring stays locked, so a weak fit cannot be tailored by accident.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=360, justify="left").pack(anchor="w", padx=16, pady=(8, 0))
        ctk.CTkLabel(gate_card, text="The score is the model's read of fit, 0 to 100. It is a judgment with reasons shown, not a precise measurement.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=360, justify="left").pack(anchor="w", padx=16, pady=(8, 14))

        dark_card = self._card(scroll)
        dark_card.grid(row=1, column=0, sticky="ew", padx=16, pady=(12, 0))
        ctk.CTkLabel(dark_card, text="Dark mode is not here yet", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(dark_card, text="Dark mode is roadmap item 2. It rides with the styling pass, after the layout is approved. Settings holds only the threshold until then.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(4, 14))

        using_card = self._card(scroll)
        using_card.grid(row=2, column=0, sticky="ew", padx=16, pady=(12, 12))
        ctk.CTkLabel(using_card, text="Using the threshold", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(using_card, text="Adjust based on your application results. Lower it for broader opportunities, raise it for tighter targeting.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(4, 0))
        ctk.CTkLabel(using_card, text="Review the match analysis to understand what drove a score, before moving the threshold to chase it.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(4, 14))

    def _on_threshold_slider_change(self, value):
        """Handle slider value changes. The slider shows the pending value;
        the current threshold only changes on Apply."""
        threshold = int(float(value))
        self._slider_value_label.configure(text=str(threshold))
        self._slider_value_label.place(relx=(threshold - 50) / 45.0, y=0, anchor="n")
        # Only update entry if it exists (prevents error during initialization)
        if hasattr(self, 'threshold_entry') and self.threshold_entry:
            self.threshold_entry.delete(0, tk.END)
            self.threshold_entry.insert(0, str(threshold))

    def _apply_threshold_change(self):
        """Apply the new threshold value"""
        try:
            new_threshold = int(self.threshold_entry.get())
            if new_threshold < 50 or new_threshold > 95:
                messagebox.showerror("Invalid Threshold", "Threshold must be between 50 and 95 percent.")
                return

            self.current_threshold = new_threshold
            self.threshold_slider.set(new_threshold)
            self.threshold_value_label.configure(text=f"{new_threshold}%")
            self._unlocks_label.configure(text=f"Tailoring unlocks at {new_threshold} or above.")
            self._slider_value_label.configure(text=str(new_threshold))
            self._slider_value_label.place(relx=(new_threshold - 50) / 45.0, y=0, anchor="n")
            self._invalidate_match()
            self._refresh_status_strip()

            messagebox.showinfo("Success", f"Minimum match threshold updated to {new_threshold}%")
            self._log_message(f"Minimum match threshold updated to {new_threshold}%", "info")

        except ValueError:
            messagebox.showerror("Invalid Input", "Please enter a valid number for the threshold.")

    def _reset_threshold_to_default(self):
        """Reset threshold to default value (80%)"""
        default_threshold = 80
        self.current_threshold = default_threshold
        self.threshold_slider.set(default_threshold)
        self.threshold_entry.delete(0, tk.END)
        self.threshold_entry.insert(0, str(default_threshold))
        self.threshold_value_label.configure(text=f"{default_threshold}%")
        self._unlocks_label.configure(text=f"Tailoring unlocks at {default_threshold} or above.")
        self._slider_value_label.configure(text=str(default_threshold))
        self._slider_value_label.place(relx=(default_threshold - 50) / 45.0, y=0, anchor="n")
        self._invalidate_match()
        self._refresh_status_strip()

        messagebox.showinfo("Success", f"Minimum match threshold reset to default ({default_threshold}%)")
        self._log_message(f"Minimum match threshold reset to default ({default_threshold}%)", "info")

    def _build_logs_view(self, view):
        """Logs: one scrolling pane with level pills, plus the note card
        about what does not appear here."""
        view.grid_columnconfigure(0, weight=1)
        view.grid_rowconfigure(0, weight=0)
        view.grid_rowconfigure(1, weight=1)
        view.grid_rowconfigure(2, weight=0)
        title_frame = ctk.CTkFrame(view, fg_color=PAGE_BG, corner_radius=0)
        title_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        self._view_title(title_frame, "Logs",
                         "What the app did, in order. Matches, blocks, saves, and errors all land here.")

        logs_card = self._card(view)
        logs_card.grid(row=1, column=0, sticky="nsew", padx=16, pady=(12, 0))
        logs_card.grid_columnconfigure(0, weight=1)
        logs_card.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(logs_card, text="Application logs", font=self._font_card_title,
                     text_color=INK, anchor="w").grid(row=0, column=0, sticky="w",
                                                      padx=16, pady=(14, 0))
        ctk.CTkLabel(logs_card, text="Newest lines appear as the app works. Read top to bottom for one run in order.",
                     font=self._font_small, text_color=MUTED_TEXT, anchor="w").grid(
                         row=1, column=0, sticky="w", padx=16)
        self._logs_frame = ctk.CTkScrollableFrame(logs_card, fg_color=CARD_BG,
                                                  corner_radius=0, border_width=0)
        self._logs_frame.grid(row=2, column=0, sticky="nsew", padx=8, pady=(8, 8))
        self._logs_frame.grid_columnconfigure(0, weight=1)

        note_card = self._card(view)
        note_card.grid(row=2, column=0, sticky="ew", padx=16, pady=(12, 12))
        ctk.CTkLabel(note_card, text="What does not appear here", font=self._font_card_title,
                     text_color=INK, anchor="w").pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(note_card, text="Grounding decisions are recorded separately in database/grounding_log.jsonl. They do not appear in this view today.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(4, 0))
        ctk.CTkLabel(note_card, text="The decision log in roadmap item 10 is a separate record and is not built yet.",
                     font=self._font_body, text_color=BODY_TEXT, anchor="w",
                     wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(4, 14))

    def _log_message(self, message, level='info'):
        """Queue a log line for the Logs view. Worker threads call this, so
        it never touches a widget; the main thread flushes the queue."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self._log_queue.put((timestamp, level, message))

        # Also log to console
        logging.log(getattr(logging, level.upper()), message)

    def _flush_log_queue(self):
        """Append queued log lines to the Logs view, on the main thread."""
        if not hasattr(self, "_logs_frame"):
            return
        while True:
            try:
                timestamp, level, message = self._log_queue.get_nowait()
            except queue.Empty:
                return
            self._append_log_row(timestamp, level, message)

    def _append_log_row(self, timestamp, level, message):
        """Add one log row: time, level pill, message. Oldest rows drop
        past 500 so the view stays light."""
        row = ctk.CTkFrame(self._logs_frame, fg_color=CARD_BG, corner_radius=0)
        row.grid(row=len(self._log_rows), column=0, sticky="ew", padx=8, pady=1)
        row.grid_columnconfigure(0, weight=0)
        row.grid_columnconfigure(1, weight=0)
        row.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(row, text=timestamp, font=self._font_mono_small,
                     text_color=MUTED_TEXT, anchor="w", width=70).grid(
                         row=0, column=0, sticky="w")
        pill_kind = {"info": "green", "warning": "amber", "error": "red"}.get(level, "gray")
        self._pill(row, level.upper(), pill_kind).grid(row=0, column=1, sticky="w", padx=(4, 12))
        ctk.CTkLabel(row, text=message, font=self._font_body, text_color=BODY_TEXT,
                     anchor="w", wraplength=620, justify="left").grid(
                         row=0, column=2, sticky="w")
        self._log_rows.append(row)
        while len(self._log_rows) > 500:
            oldest = self._log_rows.pop(0)
            oldest.destroy()
        try:
            self._logs_frame.update_idletasks()
            self._logs_frame._parent_canvas.yview_moveto(1.0)
        except Exception:
            pass

    def _show_condense_dialog(self, options, resume_text, file_path):
        """Show AI condense options with checkboxes; apply the selected ones."""
        dialog = ctk.CTkToplevel(self.master)
        dialog.title("Condense Resume - AI Suggestions")
        dialog.geometry("650x500")

        ctk.CTkLabel(
            dialog,
            text="The AI suggests these options to fit 2 pages.\nCheck the ones you want applied:",
            font=self._font_body, text_color=BODY_TEXT, anchor="w",
            justify="left",
        ).pack(padx=10, pady=10, anchor=tk.W)

        scroller = ctk.CTkScrollableFrame(dialog, fg_color="transparent", corner_radius=0)
        scroller.pack(padx=10, pady=5, fill=tk.BOTH, expand=True)
        scroller.grid_columnconfigure(0, weight=1)

        check_vars = []
        for index, opt in enumerate(options):
            var = tk.BooleanVar(value=False)
            label = (
                f"[{opt.get('type', '').upper()}] {opt.get('section', '')}: "
                f"{opt.get('description', '')} "
                f"(~{opt.get('lines_saved_estimate', '?')} lines)"
            )
            option_row = ctk.CTkFrame(scroller, fg_color="transparent", corner_radius=0)
            option_row.grid(row=index, column=0, sticky="ew", pady=4)
            option_row.grid_columnconfigure(1, weight=1)
            ctk.CTkCheckBox(option_row, text="", variable=var, width=20).grid(
                row=0, column=0, sticky="nw", padx=(0, 4))
            ctk.CTkLabel(option_row, text=label, font=self._font_body,
                         text_color=BODY_TEXT, anchor="w", wraplength=520,
                         justify="left").grid(row=0, column=1, sticky="w")
            check_vars.append((var, opt))

        def on_apply():
            from condense import apply_condense_options

            selected = [opt for var, opt in check_vars if var.get()]
            if not selected:
                messagebox.showwarning("No Selection", "Check at least one option to apply.")
                return
            try:
                dialog.configure(cursor="watch")
                dialog.update()
                revised = apply_condense_options(resume_text, selected)
                # Save revised text back so the source of truth updates
                with open(self.current_selected_app['resume_path'], 'w', encoding='utf-8') as f:
                    f.write(revised)
                style = self._record_style(self.current_selected_app)
                format_resume_file(
                    self.current_selected_app['resume_path'],
                    file_path,
                    fmt="pdf",
                    cover_letter_path=self.current_selected_app.get('cover_letter_path'),
                    style=style,
                )
                resume_pages, cover_pages = self._separate_counts_for_selection(style)
                dialog.destroy()
                if resume_pages is None:
                    msg = f"Condensed resume exported to:\n{file_path}"
                    log_suffix = "page count unavailable"
                else:
                    msg = (f"Condensed resume exported to:\n{file_path}\n\n"
                           f"Resume: {_pages_text(resume_pages)} (limit 2)\n"
                           f"Cover letter: {_pages_text(cover_pages)} (limit 1)")
                    if resume_pages > 2:
                        msg += "\n\nStill over 2 pages. You can run condense again."
                    log_suffix = (f"resume {_pages_text(resume_pages)}, "
                                  f"cover letter {_pages_text(cover_pages)}")
                messagebox.showinfo("Condense Complete", msg)
                self._log_message(f"Condense applied ({len(selected)} options), now {log_suffix}", "info")
            except Exception as e:
                dialog.configure(cursor="")
                messagebox.showerror("Condense Error", f"Failed to apply: {e}")
            finally:
                try:
                    dialog.configure(cursor="")
                except Exception:
                    pass

        btn_frame = ctk.CTkFrame(dialog, fg_color="transparent", corner_radius=0)
        btn_frame.pack(pady=10)
        self._primary_button(btn_frame, "Apply Selected", on_apply).pack(side=tk.LEFT, padx=5)
        self._outline_button(btn_frame, "Keep As Is", dialog.destroy).pack(side=tk.LEFT, padx=5)

    def clear_fields(self):
        """Clear all input fields"""
        self._abandon_review()
        self.job_title_entry.delete(0, tk.END)
        self.company_entry.delete(0, tk.END)
        self.job_desc_text.delete('1.0', tk.END)
        self.job_url_entry.delete(0, tk.END)
        self._invalidate_match()

    def set_ui_enabled(self, enabled):
        """Enable or disable UI elements during processing"""
        state = 'normal' if enabled else 'disabled'
        
        self.job_title_entry.configure(state=state)
        self.company_entry.configure(state=state)
        self.job_desc_text.configure(state=state)
        self.job_url_entry.configure(state=state)
        # Start Tailoring is only usable while a passing match is current
        if enabled:
            start_state = 'normal' if self._match_is_current() else 'disabled'
        else:
            start_state = 'disabled'
        self.tailor_button.configure(state=start_state)
        self.clear_button.configure(state=state)
        self.upload_button.configure(state=state)
        self.delete_button.configure(state=state)
        self.set_active_button.configure(state=state)
    def _check_queue(self):
        """Check for messages from worker threads"""
        self._flush_log_queue()
        try:
            while True:
                data = self.tailoring_queue.get_nowait()
                if data:
                    self.on_tailoring_complete(data)
        except queue.Empty:
            pass
        
        # Check again in 100ms
        self.master.after(100, self._check_queue)
    def _check_api_key(self):
        """Check if Gemini API key is configured with robust path detection"""
        # Try multiple possible .env locations
        possible_paths = [
            Path(__file__).parent.parent / ".env",  # Development path
            Path.cwd() / ".env",                    # Current working directory
            Path.home() / ".threshold.env",  # User home directory
        ]
        
        api_key = None
        for env_path in possible_paths:
            if env_path.exists():
                load_dotenv(dotenv_path=env_path)
                api_key = os.getenv("GEMINI_API_KEY")
                if api_key and api_key != "your_api_key_here":
                    self._log_message(f"API key loaded from {env_path}", "info")
                    return  # Success, exit early
        
        # If we get here, no valid API key found
        messagebox.showwarning(
            "API Key Missing",
            "Gemini API key not found. Please set GEMINI_API_KEY in one of these locations:\n\n"
            "1. Project root: threshold/.env\n"
            "2. Current directory: ./.env\n"
            "3. Home directory: ~/.threshold.env\n\n"
            "You can get a free API key from: https://aistudio.google.com/apikey "
        )
        self._log_message("API key missing - please configure .env file", "warning")


def main():
    """Main entry point for the application"""
    ctk.set_appearance_mode("light")
    root = ctk.CTk()
    JobAppTkinter(root)
    root.mainloop()

if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        input("Press Enter to continue...")
