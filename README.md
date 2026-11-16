# Threshold

A governed resume-tailoring system designed to refuse low-confidence output.

[License: Dual MPL-2.0/Commercial]

---

## Why governed?

Threshold is a governed resume-tailoring system designed around AI failure modes. In the app, tailoring only runs when job compatibility meets a configurable threshold, and generated content is checked against the source resume for potential grounding issues.

Most resume tools say "generate better resumes." Threshold says the system can refuse to generate. Three rules govern that:

- **Threshold gate.** In the app, tailoring runs only when the match score meets the configured threshold (default 80%). Below it, the Tailor button stays locked, so a weak fit cannot be tailored by accident. The gate is currently enforced in the app interface; backend enforcement is planned work. A resume tool that tells you no.
- **Factual grounding.** The AI is instructed to use only information from the source resume, and the prompt includes a self-check asking it to remove anything not supported by the original before outputting. That is an instruction to the model, not a guarantee about the output.
- **Output constraints.** Tailored resumes follow a fixed structure (standard sections, single column, no tables) and are designed to fit 2 pages.

The AI proposes. Rules and humans dispose.

---

## Features

Grouped by the rule each one supports:

### The threshold gate
- Configurable minimum match threshold (slider 50-95%, default 80%)
- Compatibility scoring returns a score, a verdict (STRONG, MODERATE, or WEAK), evidence, and gaps
- Tailoring stays disabled until the score meets the threshold, and editing the resume, job description, or threshold invalidates a stored passing score
- When the gate passes, the app tailors the resume and cover letter

### Factual grounding
- The AI is instructed to use only information from the source resume
- A self-check in the prompt asks the model to remove anything not supported by the original before outputting
- The prompt forbids invented experience and overselling

### Output constraints
- Fixed structure: standard sections, single column, no tables
- Designed to fit 2 pages; if a PDF runs over, the app offers to condense it with grounded cuts you approve
- Export as PDF, Word, plain text, or ATS-optimized

### Human review
- You review the score, verdict, evidence, and gaps before tailoring runs
- You review the tailored resume and cover letter before you use them
- When a PDF runs over 2 pages, you choose which cuts to approve

### Also included
- Job import from LinkedIn, email, or plain text, with job descriptions stored for later
- Role-based customization: Standard, Senior, Lead, Principal
- Custom prompt templates with validation, built-in examples, and variable preview
- Modern themed interface

---

## Evaluation

First evaluation published 2026-11-05 ([docs/evaluation_results.md](docs/evaluation_results.md)): 1 sample, a condensed resume summary against a sample Senior Manager, Technical Operations job description. Overall score 95, verdict STRONG, 3 evidence items, 0 gaps, and the threshold gate passed (95 >= 80). Grounding held: nothing in the output came from outside the source resume.

One sample is a start, not a benchmark. The next evaluations should cover a borderline posting and a clear mismatch, to test the WEAK path and below-threshold refusal.

---

## Quick Start

### Step 1: Install Dependencies
```bash
pip install -r requirements.txt
```

### Step 2: Configure API Key
```bash
cp .env.example .env
# Edit .env and add your GEMINI_API_KEY from https://aistudio.google.com/apikey
```

### Step 3: Launch Application
```bash
python gui/tkinter_app.py
```

---

## Visual Guides

### Application Icon

The Threshold application icon.

![Threshold logo](assets/Threshold.png)

## How It Works

```mermaid
flowchart TD
    A[Resume + Job Description] --> B[Compatibility Analysis]
    B --> C{Score meets threshold?}
    C -- No --> D[Refuse: no tailoring]
    C -- Yes --> E[Tailoring Engine]
    E --> F[Grounding self-check]
    F --> G[Output: tailored resume and cover letter]
```

### 1. Analyze Job Compatibility
- Paste the job description (minimum 100 characters)
- Click "Analyze Match" to get your compatibility score
- Review detailed feedback on strengths and improvement areas

### 2. Tailor Your Application Materials
- For scores meeting or exceeding the configured threshold (default 80%), the "Start Tailoring" button becomes available
- AI generates a customized resume and cover letter
- All materials are automatically saved to the output folder

### 3. Import Jobs from External Sources
- Use the "Import Job" tab to import job descriptions from:
  - Plain text
  - LinkedIn job postings (HTML source)
  - Email content
- Automatically parses job titles, companies, and descriptions

### 4. Customize AI Prompts
- Use the "Custom Prompts" tab to create and manage custom prompt templates
- Load built-in examples as starting points for your custom prompts
- Preview how variables will be substituted in your prompts
- Save custom templates for specific roles or companies

### 5. Manage and Export Your Documents
- View previously tailored applications in the "Tailored Documents" tab
- Export your materials in multiple formats:
  - PDF (professional formatting)
  - Word (.docx)
  - Plain Text (.txt)
  - ATS-Optimized (for Applicant Tracking Systems)
- Resumes are designed to fit 2 pages. If a PDF export runs over, the app offers to condense it: the AI suggests specific cuts or rewrites (oldest and least relevant first), you check the ones you want, and the revised resume is saved back automatically.
- Delete tailored documents selectively:
  - Delete only resume and cover letter (job description preserved by default)
  - Option to delete all files including job description

---

## Configuration Options

### Minimum Match Threshold
Adjust the minimum compatibility score required to enable tailoring:

#### Using the GUI (Recommended Method)
Access the **Settings** tab in the application to configure the match threshold:

1. **Slider Control**: Drag the slider to adjust the threshold from 50% to 95%
2. **Manual Entry**: Enter a specific percentage value in the text field
3. **Real-time Feedback**: Current threshold value is displayed dynamically
4. **Apply Changes**: Click "Apply Changes" to save your custom threshold
5. **Reset to Default**: Use "Reset to Default (80%)" to restore the default setting

#### Direct Code Modification (Advanced)
Edit the value in `config/settings.py`:
```python
# In config/settings.py
MIN_MATCH_THRESHOLD = 80  # Default: 80%
```

#### How Match Threshold Works
The match threshold determines when the "Start Tailoring" button becomes available:
- **Match Score ≥ Threshold**: Tailoring is enabled
- **Match Score < Threshold**: Tailoring is disabled to prevent poor-quality results

#### What 80 Means
80 is the starting default. It has not been validated: the scoring prompt gives the model no rubric and no score bands, and the only published evaluation scored 95, so the gate has never been tested near 80. Treat 80 as a starting point, not a measured cutoff. Calibration against labeled postings is planned work; see docs/score-calibration.md. Until it is done, no threshold value carries a recommendation.

#### Best Practices
1. Start with the default 80% threshold
2. Adjust based on your job application results
3. Monitor the detailed match analysis to understand score factors

### Role Levels
Choose the appropriate role level for optimal tailoring:

1. **Standard**: Entry to mid-level positions (0-5 years)
2. **Senior**: Senior-level positions (5-10 years)
3. **Lead**: Lead positions (8-15 years)
4. **Principal**: Principal/architect positions (12+ years)

Select the level that best matches the position requirements.

---

## Building Standalone Executable

```bash
# Install PyInstaller
pip install pyinstaller

# Build cross-platform executable
python build_standalone.py
```

---

## Troubleshooting

Common issues and solutions:

- "API key not found": Ensure .env file contains your GEMINI_API_KEY
- "No active resume": Upload and set a resume as active in the Resume Management tab
- "Match analysis failed": Job description must be at least 100 characters

---

## Licensing

Threshold is available under two licensing options:

### Open Source (MPL-2.0)
- Free to use, modify, and distribute
- Modifications must be open-sourced
- Perfect for individual users and open-source projects

### Commercial License
- Paid license required for proprietary use
- No requirement to open-source modifications
- Includes priority support and additional features
- Ideal for businesses and enterprise use

For commercial licensing inquiries, please contact via https://github.com/Micouwr.

See LICENSE_MPL.md and LICENSE_COMMERCIAL.md for complete license terms.



