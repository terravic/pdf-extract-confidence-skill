# PDF Word-Level Confidence Extraction Skill

An agent skill and standalone Python tool designed for conversational AI agents, LLM tool-use systems, and autonomous agent harnesses. It extracts text from PDF documents (digital vector, scanned raster, or hybrid), computes normalized per-word confidence scores in the range [0.0, 1.0], outputs structured JSON, and provides an interactive UI Dashboard for visual verification and human-in-the-loop correction. It also integrates an agentic LLM correction stage powered by Gemini 3.8 Flash configured as an adversarial single judge (with a reasoning thinking budget and image preprocessing to isolate handwriting and text from borders, comb ticks, and form lines) to review and resolve low-confidence OCR misrecognitions with surrounding context awareness.

![PDF Word-Level Confidence Extraction Skill Architecture & Workflow](assets/skill_workflow_diagram.jpg)

---

## Table of Contents

1. Project Overview & Product Requirements
2. System Architecture
3. Directory Structure
4. Installation and Setup
   - Prerequisites and OCR Engine Setup
   - Install Dependencies
   - Verify Installation
5. How to Use the Python Code
   - Command Line Interface (CLI)
   - Python Library API
   - Agentic LLM Word Correction Pipeline
6. Interactive UI Dashboard
   - Overview and Capabilities
   - Visual PDF Page and Bounding Box View
   - Confidence Cutoff Slider
   - Gemini Auto-Correction and Review Workflows
   - Human-in-the-Loop Word Editor
   - Audit Queue Review
   - Light, Dark, and System Theme Selector
   - Generating Standalone Dashboard Bundles
7. Non-Technical User Guide: Using the Skill in an Agent Harness
   - Overview for Non-Technical Users
   - What the Skill Needs to Run
   - Step-by-Step Execution Workflow
   - Understanding Confidence Scores
   - Adversarial AI Verification and Context Correction (Gemini 3.8 Flash)
   - Real-World Use Cases and Prompt Examples
   - Sample Agent Conversation and Output
   - How to Use the Visual Dashboard for Corrections
8. Sample and Test Documents
9. JSON Output Schema Reference
10. Running the Test Suite
   - Option A: Standard Python unittest (Built-in)
   - Option B: Using pytest
11. License and Contribution

---

## 1. Project Overview & Product Requirements

Standard PDF extraction tools often return plain text without indicating how reliable each extracted token is. In real-world automated document workflows (such as invoice processing, compliance audits, medical form intake, and record digitization), downstream systems need to distinguish between high-certainty text and potential OCR misrecognitions.

Detailed specifications, user stories, and architectural contracts are documented in the Product Requirements Document: [prd.md](prd.md).

This project delivers:
- Extraction Modality Detection: Automatically distinguishes between digital vector pages, scanned image pages, and hybrid layers.
- Per-Word Confidence Scoring: Every extracted word is assigned a confidence score between 0.0 and 1.0.
- Dual-Purpose JSON Output: Contains both consolidated full text for immediate NLP/LLM ingestion and a structured word-by-word array with coordinates (`bbox`) for audit trails.
- Low-Confidence Flagging: Automatically isolates words scoring below a configurable cutoff threshold (default: 0.85) into a dedicated audit array.
- Form Element Preprocessing (`FormPatchPreprocessor`): Crops sub-image patches for ambiguous tokens and uses zero-dependency morphological filters (NumPy/Pillow) to detect and suppress outer borders, baseline guidelines, and comb box divider ticks.
- Adversarial LLM Word Verification (Gemini 3.8 Flash): Configures Gemini 3.8 Flash as an adversarial single judge equipped with a reasoning thinking budget (default: 2048 tokens). It evaluates dual-view image patches (raw vs. form-stripped) and surrounding sentence context (+/- 6 tokens) to cross-examine character stroke evidence, remove spurious comb ticks, fix OCR character confusion (`INV-2O26` to `INV-2026`), and approve valid domain terms.
- Dual Review Modes: Supports Staged Review (Option A, default) with a 1-click batch application table, as well as Direct Auto-Apply (Option B) with an interactive undo stack.
- Interactive UI Dashboard: A responsive HTML/CSS/JavaScript interface featuring dynamic threshold sliders, visual PDF page bounding boxes, light/dark themes, and human-in-the-loop editing.
- Multi-Harness Compatibility: Packaged as a standard Skill (`skills/pdf-extract-confidence/SKILL.md`) that works seamlessly across standard agent harnesses, IDE extensions, and skill plugin environments.

---

## 2. System Architecture

The extractor implements a hybrid pipeline:

1. Modality Assessment:
   - Digital Vector Pages: Extracted directly via vector streams (`pdfplumber` / `pypdf`). Confidence is evaluated against character encoding integrity (valid Unicode mapping = 1.0, replacement characters or unmapped glyphs = degraded score).
   - Scanned Pages: Rendered to high-resolution bitmaps and processed via Optical Character Recognition (OCR). Word confidence is derived from character classifier softmax probabilities.
   - Hybrid Pages: Pages containing vector text alongside raster stamps or signatures are processed to extract all readable elements.
2. Coordinate Normalization: Bounding boxes are computed in standard PDF point dimensions (72 points per inch) with top-left origin.
3. Metric Computation: Global mean confidence, minimum confidence, total word count, and low-confidence counts are computed and recorded in the metadata block.
4. Adversarial Sub-Image Preprocessing & LLM Verification (Optional / On-Demand):
   - Low-confidence tokens are packaged with their surrounding context (+/- 6 tokens) into a structured schema.
   - For image-backed pages, `FormPatchPreprocessor` extracts sub-image bounding boxes and generates dual views: View A (raw image patch) and View B (enhanced patch with form borders and comb ticks suppressed).
   - Gemini 3.8 Flash acts as an adversarial judge with an allocated thinking budget (default: 2048 tokens) to verify character strokes against both views, classify artifacts, and provide corrections or approvals with explicit reasoning.
   - Corrections are staged in an audit table (Option A) or applied directly to the document token stream (Option B).
5. UI Dashboard Rendering: Interactive client-side application renders pages with SVG/DOM overlays, synchronized word selection, and real-time JSON export.
6. Schema Validation: All outputs conform to `skills/pdf-extract-confidence/resources/schema.json`.

---

## 3. Directory Structure

```text
pdf-extract-confidence-skill/
├── LICENSE                                # Apache License 2.0
├── README.md                              # Main documentation and project guide
├── prd.md                                 # Product Requirements Document
├── requirements.txt                       # Python dependencies
├── pyproject.toml                         # Packaging specification
├── assets/
│   └── skill_workflow_diagram.jpg         # Skill architecture and workflow overview
├── skills/
│   └── pdf-extract-confidence/
│       ├── SKILL.md                       # Agent skill definition and runbook
│       ├── ui/
│       │   ├── index.html                 # Interactive UI Dashboard
│       │   ├── styles.css                 # Responsive stylesheet (Light and Dark themes)
│       │   ├── app.js                     # Slider filtering, coordinate mapping, and HITL logic
│       │   ├── latest_data.js             # Embedded dataset cache for local UI preview
│       │   └── latest_extraction.json     # Last extracted JSON document payload
│       ├── scripts/
│       │   ├── extract_pdf.py             # Core extraction engine, CLI, and HTML bundler
│       │   ├── generate_samples.py        # Synthetic sample PDF generator
│       │   └── llm_correction.py          # Gemini 3.8 Flash LLM word correction engine
│       ├── resources/
│       │   ├── schema.json                # JSON Schema for extraction output
│       │   └── sample_output.json         # Reference JSON output structure
│       └── references/
│           ├── confidence_scoring.md      # Confidence scoring methodology
│           └── cloud_adapters.md          # Cloud Document OCR adapters guide
├── samples/
│   ├── 104-10062-10073.pdf                # Scanned historical record PDF (pure scan)
│   ├── 104-10062-10073_extracted.json     # Extracted JSON with OCR word confidences
│   ├── 104-10062-10073_dashboard.html     # Interactive review dashboard for scan
│   ├── sample_digital_invoice.pdf         # Synthetic digital invoice (0% PHI)
│   ├── sample_digital_invoice_extracted.json
│   ├── sample_digital_invoice_dashboard.html
│   ├── sample_handwritten_form.pdf        # Synthetic medical intake form with comb boxes
│   ├── sample_handwritten_form_extracted.json
│   ├── sample_handwritten_form_dashboard.html
│   ├── sample_mixed_report.pdf            # Synthetic mixed report (0% PHI)
│   ├── sample_mixed_report_extracted.json
│   ├── sample_mixed_report_dashboard.html
│   ├── sample_scanned_receipt.pdf         # Synthetic raster scan (0% PHI)
│   ├── sample_scanned_receipt_extracted.json
│   └── sample_scanned_receipt_dashboard.html
└── tests/
    ├── __init__.py
    ├── test_extractor.py                  # Unit, CLI, OCR, and Dashboard integration tests
    ├── test_llm_correction.py             # LLM context extraction, prompt, adversarial tests
    └── test_schema.py                     # Schema validation tests
```

---

## 4. Installation and Setup

### Prerequisites
- Python 3.9 or higher.
- **OCR Engine (required for scanned raster PDFs and image-only documents)**:
  - **macOS (Homebrew)**:
    ```bash
    brew install tesseract
    ```
  - **Debian / Ubuntu / Docker**:
    ```bash
    sudo apt-get update && sudo apt-get install -y tesseract-ocr
    ```
  - **Fedora / RHEL / CentOS**:
    ```bash
    sudo dnf install -y tesseract
    ```
  - **Windows (winget / Chocolatey)**:
    ```powershell
    winget install UB-Mannheim.TesseractOCR
    # or with Chocolatey:
    choco install tesseract
    ```
  - **Python / Rootless Environments (No System Binary Needed)**:
    ```bash
    pip install rapidocr-onnxruntime
    ```
    This pure-Python engine runs via ONNX Runtime without requiring administrative root permissions or external C++ binaries.

### Install Dependencies

```bash
pip install -r requirements.txt
```

To install development and optional OCR dependencies:

```bash
pip install -e ".[dev,ocr]"
```

### Verify Installation

Run the test suite to confirm everything is working properly:

```bash
pytest -v tests/
```

Or using standard Python built-in `unittest`:

```bash
python3 -m unittest discover -s tests -v
```

---

## 5. How to Use the Python Code

### Command Line Interface (CLI)

The extraction script can be executed directly from the terminal.

#### Basic Extraction
```bash
python3 skills/pdf-extract-confidence/scripts/extract_pdf.py \
  --input samples/sample_digital_invoice.pdf \
  --output output.json
```

#### Extract and Generate Standalone HTML Dashboard
Generate both the JSON output and a self-contained interactive dashboard bundle:
```bash
python3 skills/pdf-extract-confidence/scripts/extract_pdf.py \
  --input samples/sample_digital_invoice.pdf \
  --output output.json \
  --html-output dashboard.html
```

#### Extract with Custom Confidence Threshold
Set the cutoff threshold (between 0.0 and 1.0) below which words are flagged in the `low_confidence_words` audit list:
```bash
python3 skills/pdf-extract-confidence/scripts/extract_pdf.py \
  --input samples/sample_digital_invoice.pdf \
  --output output.json \
  --threshold 0.90
```

#### Extract with Agentic Gemini LLM Word Correction (Option A: Staged Review)
Run extraction and stage AI suggestions in the review table using Gemini 3.8 Flash:
```bash
python3 skills/pdf-extract-confidence/scripts/extract_pdf.py \
  --input samples/sample_scanned_receipt.pdf \
  --output output.json \
  --html-output receipt_dashboard.html \
  --llm-correct \
  --gemini-api-key "$GEMINI_API_KEY"
```

#### Extract and Auto-Apply Gemini Corrections Directly (Option B)
Run extraction, query Gemini 3.8 Flash, and immediately apply approved word corrections to the document:
```bash
python3 skills/pdf-extract-confidence/scripts/extract_pdf.py \
  --input samples/sample_scanned_receipt.pdf \
  --output output.json \
  --html-output receipt_dashboard.html \
  --llm-correct \
  --llm-auto-apply \
  --gemini-api-key "$GEMINI_API_KEY"
```

#### Enforce Extraction Mode
Choose between `auto` (default), `digital`, or `ocr`:
```bash
python3 skills/pdf-extract-confidence/scripts/extract_pdf.py \
  --input samples/sample_scanned_receipt.pdf \
  --output output.json \
  --mode ocr
```

#### Validate Against JSON Schema
Append `--validate` to verify that the generated output complies with `schema.json`:
```bash
python3 skills/pdf-extract-confidence/scripts/extract_pdf.py \
  --input samples/sample_mixed_report.pdf \
  --output output.json \
  --validate
```

#### CLI Options Reference

Option | Type | Default | Description
:--- | :--- | :--- | :---
`-i, --input` | String | (Required) | Path to the PDF file to process.
`-o, --output` | String | None | Path to save output JSON. If omitted, prints to stdout.
`--html-output` | String | None | Path to generate a standalone interactive HTML dashboard.
`-t, --threshold` | Float | `0.85` | Cutoff score in range [0.0, 1.0] for low-confidence audit list.
`-m, --mode` | String | `auto` | Extraction modality: `auto`, `digital`, or `ocr`.
`--llm-correct` | Flag | `False` | Run Adversarial Gemini 3.8 Flash LLM word correction on low-confidence tokens.
`--llm-auto-apply` | Flag | `False` | Auto-apply LLM corrections directly (Option B) instead of staging.
`--llm-model` | String | `gemini-3.8-flash` | Gemini model ID for corrections (default: `gemini-3.8-flash`).
`--thinking-budget` | Integer | `2048` | Thinking budget token allocation for Gemini 3.8 Flash reasoning.
`--no-preprocess-patches` | Flag | `False` | Disable sub-image patch preprocessing (form borders, comb ticks).
`--gemini-api-key` | String | None | Gemini API Key (or set via `GEMINI_API_KEY` env var).
`--mock-llm` | Flag | `False` | Uses local heuristic mock for testing without API keys.
`--tesseract-cmd` | String | None | Explicit path to Tesseract binary (or set via `TESSERACT_CMD` env var).
`--dpi` | Integer | `200` | Rendering resolution (DPI) for rasterizing pages before OCR.
`--validate` | Flag | `False` | Validates generated JSON against `resources/schema.json`.
`--compact` | Flag | `False` | Produces unformatted compact JSON instead of indented output.
`--sync-ui` | Flag | `False` | Opt-in: writes `ui/latest_extraction.json` and `ui/latest_data.js` inside the skill UI workspace.

---

### Python Library API

You can import and use the extractor directly within your own Python applications.

```python
from pathlib import Path
from skills.pdf_extract_confidence.scripts.extract_pdf import (
    PDFConfidenceExtractor,
    generate_html_dashboard,
)
from skills.pdf_extract_confidence.scripts.llm_correction import (
    FormPatchPreprocessor,
    GeminiWordCorrector,
)

# Initialize extractor with default threshold
extractor = PDFConfidenceExtractor(default_threshold=0.85)

# Process PDF document
result = extractor.extract(
    pdf_path="samples/sample_digital_invoice.pdf",
    threshold=0.85,
    mode="auto"
)

# Access document metadata
print("Filename:", result.filename)
print("Total Words:", result.total_words)
print("Mean Confidence:", result.mean_confidence)
print("Low Confidence Words Count:", result.low_confidence_count)

# Access full extracted text
print("Document Text:\n", result.full_text)

# Access per-word confidence data on page 1
for word_item in result.pages[0].words[:5]:
    print(f"Word: {word_item.word:<15} | Confidence: {word_item.confidence:.2f} | Source: {word_item.source}")

# Export to JSON string or dictionary
json_data = result.to_json(indent=2)
output_dict = result.to_dict()

# Optional: Run Adversarial Gemini 3.8 Flash LLM Word Correction Pipeline with Thinking Budget
corrector = GeminiWordCorrector(model="gemini-3.8-flash", thinking_budget=2048)
suggestions = corrector.correct_low_confidence_tokens(output_dict)
enhanced_dict = corrector.apply_suggestions(output_dict, suggestions, auto_apply_all=False)

# Generate standalone HTML Dashboard
generate_html_dashboard(enhanced_dict, "invoice_dashboard.html")
```

---

## 6. Interactive UI Dashboard

The UI Dashboard (`skills/pdf-extract-confidence/ui/index.html`) is a responsive, single-page application built with HTML, CSS, and JavaScript. It runs directly inside iframe containers in agent applications as well as in any modern desktop web browser.

### Features & Capabilities

1. **Visual Document Page & Bounding Box View (Left Pane)**:
   - Displays the rendered PDF page geometry with standard point coordinate scaling (72 points per inch).
   - Supports digital vector invoices, multi-page reports, and scanned thermal receipts with adapted typography and document modality badges (`Digital Vector`, `Hybrid Multi-Page`, `Scanned OCR Receipt`).
   - Overlays interactive bounding boxes for every extracted word token:
     - **Red/Amber outline**: Word confidence is strictly below the global cutoff threshold.
     - **Subtle Green outline**: Word confidence meets or exceeds the cutoff threshold.
     - **Blue outline**: Word corrected by Gemini LLM.
     - **Purple outline**: Word manually edited and verified by a human reviewer.
     - **Solid Blue outline with glow**: Currently selected word token.
   - Clicking any bounding box on the page automatically selects the word, focuses it in the Inspector, and highlights its position in the token stream.
   - Includes zoom controls (`-`, `100%`, `+`, `Reset`) and multi-page stepper controls (`Previous Page`, `Next Page`).

2. **Global Cutoff Threshold Slider & Number Input**:
   - Continuous range slider linked two-way to an editable number input field (range: `0.00` to `1.00`).
   - Adjusting either the slider or the number field instantly updates:
     - The global threshold value and percentage badge.
     - Highlight colors on the visual document view.
     - Low-confidence badge counts and filter button counters.
     - The populated items in the Audit Review Queue.

3. **Gemini Auto-Correction and Review Workflows**:
   - **Header Auto-Correct Button**: Click **[Auto-Correct with Gemini]** in the header to run batch analysis across all low-confidence words.
   - **Settings Configuration**: Choose your preferred model (`Gemini 3.8 Flash` by default, or `Gemini 2.5 Flash` / `Gemini 2.5 Pro`), configure your Gemini API Key, and toggle between Option A (Staged Review Table) and Option B (Direct Auto-Apply).
   - **Inspector AI Suggest**: Click **[AI Suggest]** on any individual token to request an instant context-aware recommendation for that specific word.
   - **Option A (Staged Review Table)**: Displays all AI recommendations in an interactive table with original word, suggested word, confidence score, action, and reasoning. Review individual suggestions or apply all at once with **[Apply All Approved Suggestions]**.
   - **Option B (Direct Auto-Apply)**: Automatically updates document text and bounding boxes immediately, with full state preservation.
   - **Undo Stack**: Multi-step undo mechanism allows reverting AI corrections at any time.

4. **Active View Filter Buttons**:
   - **All Words**: Displays all extracted word tokens on both the document sheet and the text stream.
   - **Low Confidence Only**: Dims high-confidence text to a subtle background watermark while highlighting all sub-threshold tokens with bright red bounding boxes, and filters the text stream to show only low-confidence tokens.
   - **Corrected Only**: Dims uncorrected text while spotlighting corrected tokens in purple/blue, and filters the text stream to show only verified tokens.

5. **Right-Pane Tabbed Workspace**:
   - **Tab 1: Document Text & Word Inspector**:
     - Word Inspector card showing word text, animated confidence meter bar, extraction source (`digital` vs `ocr`), page number, and bounding box coordinates (`x0`, `top`, `x1`, `bottom`).
     - Manual correction text field with **Apply** (Enter key) and **Approve** buttons.
     - Quick navigation buttons to cycle through issues across pages with **[< Prev Issue]** and **[Next Issue >]**.
     - Live interactive token flow stream with search filtering.
   - **Tab 2: Full Plain Text**:
     - Displays the continuous, consolidated plain text extracted from the entire PDF document across all pages.
     - Includes a one-click **[Copy Text]** button for easy copying into external applications.
   - **Tab 3: JSON Output**:
     - Live formatted view of the extraction JSON adhering strictly to `schema.json`.
     - Automatically updates in real time as corrections are made on the PDF document view.
     - Includes dedicated **[Copy JSON]** and **[Download JSON]** buttons.
   - **Tab 4: Audit Review Queue**:
     - Enumerates all tokens currently scoring below the active cutoff threshold.
     - Displays word text, confidence score badge, source, and page number with a one-click **[Inspect]** jump button.

6. **Light, Dark, and System Theme Selector**:
   - Icon-only 3-way segmented theme selector (Light / Dark / System) in the header with live OS `prefers-color-scheme` sync.
   - Uses tailored CSS color tokens and persists user preference safely across sessions.

7. **Import and Export**:
   - **Load JSON**: Open any existing extraction JSON file via the file picker to populate the entire dashboard.
   - **View JSON**: View formatted JSON in an interactive modal with single-click clipboard copy.
   - **Export Corrected JSON**: Download the updated JSON file containing all manual edits, AI suggestions, updated word counts, and modified confidence metrics.

---

## 7. Non-Technical User Guide: Using the Skill in an Agent Harness

This section is written for non-technical users, business operations specialists, data reviewers, and compliance officers who want to use this skill through conversational AI agent assistants and document review workflows.

### Overview for Non-Technical Users

When you upload a PDF file (such as an invoice, receipt, legal contract, or medical intake form) to an AI assistant, two outcomes are critical:
1. The text must be extracted accurately into a readable, structured format.
2. You need full visibility into whether critical numbers, dates, or handwritten names were recognized with high certainty or potential OCR errors.

This skill automatically evaluates every single word in your document and scores it on a scale from 0.0 to 1.0 (0% to 100% confidence). If any word is blurry, faint, degraded by scanner noise, or obstructed by form elements (like boxed letter comb ticks or borders), the skill flags it immediately. You can review flagged words using an interactive visual dashboard or let Gemini 3.8 Flash evaluate sub-image crops as an adversarial judge with reasoning thinking to propose verified corrections automatically.

---

### What the Skill Needs to Run

To use this skill in an AI chat window or agent workflow, you provide:
1. **Your PDF File**: Upload the PDF file directly to the chat, or reference its relative workspace path (for example, `samples/sample_digital_invoice.pdf`, `samples/sample_handwritten_form.pdf`, or `samples/sample_scanned_receipt.pdf`).
2. **Your Request in Plain Language**: State your target objective (for example, extract text, audit word confidence scores, or generate an interactive evaluation dashboard).
3. **(Optional) Quality Threshold**: Specify an accuracy cutoff (such as "flag any word below 90% confidence"). The default threshold is 85% (0.85).
4. **(Optional) Adversarial Auto-Correction**: Instruct the agent to run Gemini 3.8 Flash with thinking budget reasoning to review flagged words against cropped document image patches.
5. **(For Scanned Documents Only)**: If your document contains scanned pages without digital text streams, an OCR engine (such as Tesseract or pure-Python RapidOCR) must be installed in the runtime environment (`brew install tesseract` on macOS, `sudo apt-get install tesseract-ocr` on Linux, or `winget install UB-Mannheim.TesseractOCR` on Windows).

---

### Step-by-Step Execution Workflow

Follow these steps when interacting with an AI agent:

1. **Step 1: Open the Chat Interface**: Start a session in your conversational AI assistant or agent interface.
2. **Step 2: Provide Your PDF Document**: Drag and drop the PDF file into the conversation or specify its file path.
3. **Step 3: State Your Prompt**: Type your request describing what documents to process and what threshold to apply.
4. **Step 4: Review the AI Extraction Summary**: The assistant analyzes the document and reports:
   - Total pages and word count.
   - Extraction modality detected (`digital`, `ocr`, or `hybrid`).
   - Mean confidence score across the document.
   - Count of words scoring below the cutoff threshold.
   - Granular itemization of flagged words with page numbers and bounding box locations.
   - Adversarial verification findings from Gemini 3.8 Flash, distinguishing handwriting strokes from form borders or comb tick artifacts.
5. **Step 5: Open the Visual Dashboard**: Open the generated standalone HTML dashboard (`dashboard.html` or document-specific bundle) in any browser or web preview pane to visually inspect word bounding boxes on the rendered page, slide the threshold cutoff, review proposed AI corrections in the audit queue, or apply manual edits.

---

### Understanding Confidence Scores

The confidence score indicates how certain the extraction and vision model is that a given token was recognized accurately:

Score Range | Reliability Assessment | Typical Scenario | Recommended Action
:--- | :--- | :--- | :---
`1.00 (100%)` | Absolute Certainty | Clean digital native text generated directly from digital word processors, PDF generators, or billing systems. | No manual review required.
`0.85 - 0.99 (85% to 99%)` | High Certainty | Clean scans with sharp contrast, standard fonts, and high scan resolution. | High accuracy; spot checks only.
`0.70 - 0.84 (70% to 84%)` | Moderate Certainty | Scanned text with slight blur, minor rotation skew, small fonts, or faded ribbon print. | Recommended for automated AI verification or targeted review.
`< 0.70 (Below 70%)` | Low Certainty | Heavy background noise, faint printing, smudges, handwritten text, or form borders/comb ticks intersecting characters. | Flagged in the Audit Review Queue for verification.

---

### Adversarial AI Verification and Context Correction (Gemini 3.8 Flash)

When processing physical scans, OCR engines often confuse character shapes or misinterpret form layout lines as characters. The skill pairs a sub-image preprocessing engine (`FormPatchPreprocessor`) with Gemini 3.8 Flash configured as an adversarial judge. Equipped with a reasoning thinking budget (default: 2048 tokens), Gemini analyzes dual-view crops (raw image crop vs. form-stripped crop) alongside surrounding sentence context (+/- 6 tokens) under a strict verification policy:

Document Type | OCR Extraction Challenge | Visual / Context Signal | Adversarial AI Decision | Technical Explanation
:--- | :--- | :--- | :--- | :---
**Medical Intake Form** | Boxed character entry reads `|Smith|` (confidence: 0.65) | Patient Name field with vertical comb divider ticks (`|`) touching handwritten letters `S` and `h`. | Correct to `Smith` (`verdict="correct_form_artifact"`) | Form preprocessor isolates vertical comb ticks; thinking model verifies stroke continuity and removes boundary ticks.
**Medical Intake Form** | Handwritten date of birth reads `O9/12/1984` (confidence: 0.71) | Month digits filled by hand in date field: "DOB: O9/12/1984". | Correct to `09/12/1984` (`verdict="correct_handwriting"`) | Uppercase letter `O` verified against handwriting strokes as digit `0` in standard date pattern.
**Commercial Invoice** | Invoice number reads `INV-2O26` (confidence: 0.68) | Header section reads: "Invoice Number: INV-2O26 Date: 2026-08-28". | Correct to `INV-2026` (`verdict="correct_form_artifact"`) | Digit `0` misclassified as uppercase letter `O` within standard alphanumeric billing code format.
**Point-of-Sale Receipt** | Line item account code reads `12345)` (confidence: 0.62) | Trailing scan boundary noise creates stray parenthesis: "Account 12345) due upon receipt". | Correct to `12345` (`verdict="correct_form_artifact"`) | Unmatched closing delimiter without preceding opening parenthesis; stripped as raster scan noise.
**Point-of-Sale Receipt** | Address token reads `Boulevard,` (confidence: 0.74) | Store address line: "100 Enterprise Boulevard, Suite 400". | Approve as `Boulevard,` (`verdict="approve_accurate"`) | Grammatically appropriate comma separating address components; preserved as legitimate text.
**Technical Report** | High-frequency term reads `100kHz` (confidence: 0.73) | Electrical specifications: "Operating frequency: 100kHz at nominal load". | Approve as `100kHz` (`verdict="approve_accurate"`) | Valid unit abbreviation confirmed by surrounding context; adversarial judge prevents dictionary over-correction.

---

### Real-World Use Cases and Prompt Examples

Copy and adapt these prompts directly into your AI chat session:

#### Use Case 1: Digital Invoice Extraction with Quality Verification
> "Please extract all text and word confidence scores from `samples/sample_digital_invoice.pdf`. Verify that all billing codes and totals meet a 90% confidence threshold and save the structured result to `extracted_invoice.json`."

#### Use Case 2: Medical Intake Form with Handwritten Entries and Comb Boxes
> "Process the handwritten patient intake form at `samples/sample_handwritten_form.pdf`. Enable form patch preprocessing to strip comb box ticks, run the adversarial Gemini 3.8 Flash model with thinking budget to verify handwritten names and dates, and generate an interactive dashboard."

#### Use Case 3: Thermal Scanned Receipt with Ambiguous Characters
> "Extract the scanned receipt `samples/sample_scanned_receipt.pdf` using OCR mode. Flag any word scoring below 85% confidence, stage AI suggestions for reviewed items, and output the interactive dashboard as `receipt_dashboard.html`."

#### Use Case 4: Automated Batch Correction (Direct Auto-Apply)
> "Run confidence extraction on `samples/sample_scanned_receipt.pdf` in OCR mode with `--llm-correct` and `--llm-auto-apply`. Apply all approved corrections directly to the document text and output a summary of updated tokens."

#### Use Case 5: Historical Government Record Audit
> "Analyze the scanned archive document `samples/104-10062-10073.pdf` at an 85% threshold. Isolate all low-confidence OCR tokens into an audit queue and generate a standalone HTML dashboard for manual review."

---

### Sample Agent Conversation and Output

When executed in an agent environment, the skill produces a structured, readable summary:

```text
User:
Please extract text from samples/sample_handwritten_form.pdf, audit low-confidence tokens, and run adversarial Gemini 3.8 Flash verification. Also generate the review dashboard.

Agent:
Extraction and Verification Summary for sample_handwritten_form.pdf:
- Modality: OCR / Raster Scan
- Total Pages: 1
- Total Words Extracted: 52
- Mean Confidence Score: 0.8920 (89.2%)
- Low-Confidence Tokens (< 85%): 3
- Form Element Preprocessing: Active (Outer borders, baseline rules, and comb box ticks evaluated)
- Adversarial LLM Verification (Gemini 3.8 Flash, Thinking Budget: 2048 tokens):
  1. '|Smith|' (confidence: 0.65) -> Corrected to 'Smith'
     Verdict: correct_form_artifact | Reason: Stripped form comb box divider tick marks '|' from word boundaries.
  2. 'O9/12/1984' (confidence: 0.71) -> Corrected to '09/12/1984'
     Verdict: correct_handwriting | Reason: Character 'O' verified as digit '0' in handwritten date pattern.
  3. 'Prescriptions:' (confidence: 0.81) -> Approved as 'Prescriptions:'
     Verdict: approve_accurate | Reason: Legitimate printed section header with valid colon punctuation.

Structured JSON output saved to: 'samples/sample_handwritten_form_extracted.json'
Interactive Review Dashboard generated at: 'samples/sample_handwritten_form_dashboard.html'
```

---

### How to Use the Visual Dashboard for Corrections

The generated HTML dashboard provides a self-contained, browser-based human-in-the-loop review interface:

1. **Adjusting the Cutoff Slider**:
   - Move the **Confidence Cutoff Threshold** slider at the top left (e.g., from 85% to 90%).
   - The document view immediately recolors bounding boxes, and the audit counter updates dynamically.
2. **Inspecting Words on the Rendered Document**:
   - The left pane displays the document page with overlaid coordinate boxes:
     - Amber/Red outline: Confidence below threshold.
     - Subtle Green outline: Confidence meets or exceeds threshold.
     - Blue outline: AI-corrected token.
     - Purple outline: Manually edited token.
   - Click any bounding box on the page to focus the word in the Word Inspector.
3. **Reviewing AI Recommendations**:
   - Click **[Auto-Correct with Gemini]** in the header to run batch verification across all flagged words.
   - In Option A (Staged Review Table), review each proposed correction, read the adversarial reasoning trace, and click **[Apply All Approved Suggestions]** or apply items individually.
   - Click **[AI Suggest]** on any individual token to request an on-demand recommendation for that specific word.
4. **Applying Manual Edits**:
   - In the Word Inspector card, type the corrected text into the input field and click **Apply** (or press Enter).
   - The token text updates in real time across the page and text flow, its confidence updates to 1.0 (marked as human-edited), and the low-confidence count decrements.
5. **Navigating the Audit Queue**:
   - Click the **Audit Queue** tab in the right pane to browse all sub-threshold tokens.
   - Click **Inspect** beside any entry to pan and highlight the token on the PDF page.
6. **Switching Themes**:
   - Switch between **Light**, **Dark**, and **System** themes using the icon-only segmented selector in the header.
7. **Exporting Data**:
   - Click **Export Corrected JSON** to download the updated JSON payload containing all manual edits, AI suggestions, modified word counts, and confidence metrics.

---

## 8. Sample and Test Documents

The `samples/` directory contains synthetic test documents and historical scan samples:

- `samples/104-10062-10073.pdf`: A 6-page scanned historical government record (pure raster scans with zero digital vector text) used to evaluate OCR recognition, coordinate mapping, and low-confidence token isolation under real-world scan degradation.
- `samples/sample_digital_invoice.pdf`: A clean vector PDF invoice containing header details, customer ID, itemized tables, and payment instructions.
- `samples/sample_handwritten_form.pdf`: A synthetic medical intake form featuring boxed comb entry fields, horizontal baseline rules, and simulated handwritten text (patient name, ID number, date of birth) used to test `FormPatchPreprocessor` comb tick suppression and adversarial Gemini 3.8 Flash handwriting verification.
- `samples/sample_scanned_receipt.pdf`: A rasterized simulated receipt with subtle rotation skew and blur artifacts to test OCR behavior.
- `samples/sample_mixed_report.pdf`: A two-page corporate infrastructure report containing digital text and an embedded approval stamp image.

To regenerate the synthetic sample files at any time, run:

```bash
python3 skills/pdf-extract-confidence/scripts/generate_samples.py
```

---

## 9. JSON Output Schema Reference

The output JSON contains four top-level sections:

```json
{
  "metadata": {
    "filename": "sample_document.pdf",
    "total_pages": 2,
    "extraction_engine": "hybrid_extractor",
    "timestamp_utc": "2026-09-03T12:00:00.000000+00:00",
    "total_words": 142,
    "mean_confidence": 0.9850,
    "min_confidence": 0.7200,
    "low_confidence_count": 1,
    "low_confidence_threshold": 0.85,
    "llm_corrections_count": 1,
    "llm_model": "gemini-3.8-flash",
    "thinking_budget": 2048
  },
  "full_text": "Complete consolidated text from the entire document...",
  "pages": [
    {
      "page_number": 1,
      "page_type": "ocr",
      "width": 612.0,
      "height": 792.0,
      "word_count": 85,
      "mean_confidence": 0.9850,
      "text": "Page 1 extracted plain text...",
      "words": [
        {
          "word": "INV-2026",
          "confidence": 1.0,
          "source": "ocr",
          "bbox": {
            "x0": 54.0,
            "top": 72.0,
            "x1": 104.2,
            "bottom": 88.0
          },
          "llm_corrected": true,
          "original_word": "INV-2O26",
          "correction_source": "gemini-3.8-flash",
          "correction_reason": "OCR letter 'O' corrected to digit '0' in invoice code"
        }
      ]
    }
  ],
  "low_confidence_words": [
    {
      "word": "Il10O",
      "confidence": 0.7200,
      "page": 2,
      "source": "ocr",
      "bbox": {
        "x0": 120.0,
        "top": 200.0,
        "x1": 150.0,
        "bottom": 212.0
      },
      "reason": "ocr_uncertainty"
    }
  ]
}
```

### Schema Properties

Field | Type | Description
:--- | :--- | :---
`metadata.filename` | string | Name of the processed PDF.
`metadata.total_pages` | integer | Total number of pages.
`metadata.total_words` | integer | Total count of word tokens extracted.
`metadata.mean_confidence` | number | Overall average word confidence [0.0 to 1.0].
`metadata.min_confidence` | number | Minimum confidence recorded across all words.
`metadata.low_confidence_count` | integer | Number of words scoring below the cutoff threshold.
`metadata.llm_corrections_count` | integer | Total count of words corrected via Gemini LLM.
`metadata.llm_model` | string | Gemini model identifier used for corrections.
`full_text` | string | Consolidated plain text for direct NLP/LLM ingestion.
`pages[].words[].bbox` | object | Exact bounding box coordinates in PDF points (`x0`, `top`, `x1`, `bottom`).
`pages[].words[].source` | string | Origin of token: `digital`, `ocr`, `cloud_docai`, or `cloud_textract`.
`pages[].words[].llm_corrected` | boolean | Indicates whether token was corrected by the LLM.
`pages[].words[].original_word` | string | Original word token before LLM or human correction.
`pages[].words[].correction_reason` | string | Explanation of why token was corrected or approved.
`low_confidence_words` | array | Filtered list of words requiring audit or verification.

---

## 10. Running the Test Suite

The project includes an automated test suite verifying digital extraction, scanned/raster OCR extraction, confidence scoring boundaries, threshold filtering, CLI execution, HTML dashboard generation, LLM context windowing, prompt generation, mock/live LLM correction, Option A/B workflows, and JSON schema compliance.

The tests are written using Python's standard library `unittest` framework, so they run out-of-the-box without requiring third-party test runners, while remaining fully compatible with `pytest`.

### Option A: Standard Python `unittest` (Built-in)

Run all tests using Python's standard library `unittest` test discovery:

```bash
python3 -m unittest discover -s tests -v
```

Or run individual test modules directly:

```bash
python3 tests/test_extractor.py
python3 tests/test_llm_correction.py
python3 tests/test_schema.py
```

Expected Output:
```text
test_cli_execution (test_extractor.TestPDFConfidenceExtractor.test_cli_execution) ... ok
test_cli_execution_with_html_output (test_extractor.TestPDFConfidenceExtractor.test_cli_execution_with_html_output) ... ok
test_cli_execution_with_ocr_flags (test_extractor.TestPDFConfidenceExtractor.test_cli_execution_with_ocr_flags) ... ok
test_custom_threshold_filtering (test_extractor.TestPDFConfidenceExtractor.test_custom_threshold_filtering) ... ok
test_digital_invoice_extraction (test_extractor.TestPDFConfidenceExtractor.test_digital_invoice_extraction) ... ok
test_digital_word_encoding_evaluation (test_extractor.TestPDFConfidenceExtractor.test_digital_word_encoding_evaluation) ... ok
test_file_not_found (test_extractor.TestPDFConfidenceExtractor.test_file_not_found) ... ok
test_generate_html_dashboard (test_extractor.TestPDFConfidenceExtractor.test_generate_html_dashboard) ... ok
test_missing_ocr_fallback_handling (test_extractor.TestPDFConfidenceExtractor.test_missing_ocr_fallback_handling) ... ok
test_mixed_report_extraction (test_extractor.TestPDFConfidenceExtractor.test_mixed_report_extraction) ... ok
test_ocr_scan_jfk_document (test_extractor.TestPDFConfidenceExtractor.test_ocr_scan_jfk_document) ... ok
test_scanned_receipt_extraction (test_extractor.TestPDFConfidenceExtractor.test_scanned_receipt_extraction) ... ok
test_adversarial_form_element_heuristics (test_llm_correction.TestLLMCorrectionEngine.test_adversarial_form_element_heuristics) ... ok
test_cli_llm_flags_execution (test_llm_correction.TestLLMCorrectionEngine.test_cli_llm_flags_execution) ... ok
test_context_window_extraction (test_llm_correction.TestLLMCorrectionEngine.test_context_window_extraction) ... ok
test_default_model_identifier (test_llm_correction.TestLLMCorrectionEngine.test_default_model_identifier) ... ok
test_form_patch_preprocessor (test_llm_correction.TestLLMCorrectionEngine.test_form_patch_preprocessor) ... ok
test_heuristic_ocr_fixes (test_llm_correction.TestLLMCorrectionEngine.test_heuristic_ocr_fixes) ... ok
test_multimodal_crop_helpers (test_llm_correction.TestLLMCorrectionEngine.test_multimodal_crop_helpers) ... ok
test_option_a_staged_suggestions_attachment (test_llm_correction.TestLLMCorrectionEngine.test_option_a_staged_suggestions_attachment) ... ok
test_option_b_direct_auto_apply (test_llm_correction.TestLLMCorrectionEngine.test_option_b_direct_auto_apply) ... ok
test_prompt_generation_schema (test_llm_correction.TestLLMCorrectionEngine.test_prompt_generation_schema) ... ok
test_thinking_aware_response_parser (test_llm_correction.TestLLMCorrectionEngine.test_thinking_aware_response_parser) ... ok
test_invalid_confidence_range_rejected (test_schema.TestSchemaValidation.test_invalid_confidence_range_rejected) ... ok
test_invalid_structure_rejected (test_schema.TestSchemaValidation.test_invalid_structure_rejected) ... ok
test_schema_file_exists (test_schema.TestSchemaValidation.test_schema_file_exists) ... ok
test_valid_digital_output_passes_validation (test_schema.TestSchemaValidation.test_valid_digital_output_passes_validation) ... ok
test_valid_llm_corrected_output_passes_validation (test_schema.TestSchemaValidation.test_valid_llm_corrected_output_passes_validation) ... ok
test_valid_mixed_output_passes_validation (test_schema.TestSchemaValidation.test_valid_mixed_output_passes_validation) ... ok

----------------------------------------------------------------------
Ran 29 tests in 34.970s

OK
```

### Option B: Using `pytest`

If you have `pytest` installed, you can also run:

```bash
pytest -v tests/
```

Expected Output:
```text
tests/test_extractor.py::TestPDFConfidenceExtractor::test_cli_execution PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_cli_execution_with_html_output PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_cli_execution_with_ocr_flags PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_custom_threshold_filtering PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_digital_invoice_extraction PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_digital_word_encoding_evaluation PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_file_not_found PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_generate_html_dashboard PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_missing_ocr_fallback_handling PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_mixed_report_extraction PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_ocr_scan_jfk_document PASSED
tests/test_extractor.py::TestPDFConfidenceExtractor::test_scanned_receipt_extraction PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_adversarial_form_element_heuristics PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_cli_llm_flags_execution PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_context_window_extraction PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_default_model_identifier PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_form_patch_preprocessor PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_heuristic_ocr_fixes PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_multimodal_crop_helpers PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_option_a_staged_suggestions_attachment PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_option_b_direct_auto_apply PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_prompt_generation_schema PASSED
tests/test_llm_correction.py::TestLLMCorrectionEngine::test_thinking_aware_response_parser PASSED
tests/test_schema.py::TestSchemaValidation::test_invalid_confidence_range_rejected PASSED
tests/test_schema.py::TestSchemaValidation::test_invalid_structure_rejected PASSED
tests/test_schema.py::TestSchemaValidation::test_schema_file_exists PASSED
tests/test_schema.py::TestSchemaValidation::test_valid_digital_output_passes_validation PASSED
tests/test_schema.py::TestSchemaValidation::test_valid_llm_corrected_output_passes_validation PASSED
tests/test_schema.py::TestSchemaValidation::test_valid_mixed_output_passes_validation PASSED
```

---

## 11. License and Contribution

This project is licensed under the Apache License, Version 2.0 (the "License"). You may not use this project except in compliance with the License.

You may obtain a copy of the License in the [LICENSE](LICENSE) file located in the root of this repository, or online at:

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the [LICENSE](LICENSE) file for the specific language governing permissions and limitations under the License.

Contributions and extensions (such as additional cloud engine connectors, specialized preprocessing pipelines, or customized UI dashboard themes) are welcome under the terms of the Apache 2.0 License.
