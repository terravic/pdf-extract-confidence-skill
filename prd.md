# Product Requirements Document (PRD)

## PDF Word-Level Confidence Extraction Skill

- Document Version: 2.0.0
- Document Status: Approved
- Category: Document Processing / Natural Language Processing / OCR Quality Auditing

---

## 1. Executive Overview

Standard PDF extraction utilities generally return unstructured plain text without indicating how reliable each extracted token is. When downstream applications (such as automated data ingestion, contract analysis, regulatory compliance, and search indexing) consume this text, they cannot differentiate between high-certainty digital characters and degraded OCR misrecognitions.

The PDF Word-Level Confidence Extraction Skill provides an automated pipeline that extracts text from digital, scanned, and hybrid PDF files, assigns a normalized confidence score (0.0 to 1.0) to every word token, isolates low-confidence tokens for review, and applies an adversarial visual model (Gemini 3.8 Flash with a thinking budget and image preprocessing) to audit and correct misrecognitions before data is ingested into downstream systems.

---

## 2. Problem Statement and Objectives

### 2.1 Core Problems

1. **Unquantified Extraction Errors**: Traditional tools omit confidence values. Downstream models ingest silent errors, such as reading account number `INV-2026` as `INV-2O26` or date `1971` as `1971!`.
2. **Form Element Interference**: Structured documents (medical intake forms, tax filings, invoices) contain background design elements such as character comb boxes, cell border rules, and horizontal guidelines. OCR engines frequently mistake these lines for characters (such as reading comb tick `|` as `I`, `1`, `l`, or `!`, or baseline underscores as hyphens).
3. **Model Complaisance and Hallucination**: Naive language model post-processors often exhibit an agreeability bias, either accepting distorted OCR tokens or hallucinating common dictionary words that do not match the physical ink strokes on the document.
4. **Human Review Overhead**: Reviewing entire multi-page documents manually is inefficient. Operators require targeted, exception-based review queues focused strictly on ambiguous tokens.

### 2.2 Product Objectives

- **Automated Modality Detection**: Automatically determine whether pages contain digital vector streams, scanned images, or hybrid layers.
- **Normalized Confidence Scoring**: Produce consistent 0.0 to 1.0 confidence ratings across digital parsing and OCR engines.
- **Sub-Image Preprocessing Engine**: Programmatically detect and suppress form borders, comb tick marks, and baseline rules to isolate pure handwritten and printed ink strokes.
- **Adversarial Single-Judge Verification**: Employ Gemini 3.8 Flash configured with a reasoning thinking budget to rigorously cross-examine OCR hypotheses against dual-view sub-image crops.
- **Dual-Purpose JSON Output**: Provide complete plain text for immediate text consumption alongside granular bounding box and audit metadata.
- **Interactive HITL Workspace**: Offer a standalone single-file HTML evaluation dashboard enabling manual and automated token corrections.

---

## 3. User Personas

| Persona | Role | Primary Need |
| :--- | :--- | :--- |
| **Pipeline Engineer** | Automates batch document ingestion into databases or search indexes. | Reliable CLI tools, schema-validated JSON outputs, and programmatic error thresholds. |
| **Document Quality Auditor** | Inspects extracted legal, medical, or financial records for accuracy. | Visual coordinate overlays, side-by-side sub-image crops, and confidence distribution metrics. |
| **Non-Technical Reviewer** | Business operations specialist managing exception queues. | Simple web dashboard, intuitive threshold slider, and 1-click AI correction approvals. |

---

## 4. Functional Requirements

### 4.1 Ingestion and Modality Detection

- **FR-1.1**: The system must accept any standard PDF document via CLI argument (`-i, --input`) or Python API.
- **FR-1.2**: The system must inspect each page and categorize it into one of four extraction modalities:
  - `digital`: Native vector text stream extracted directly.
  - `ocr`: Raster image rendered at target DPI and processed via OCR engine.
  - `hybrid`: Mixed vector and raster elements on a single page.
  - `empty`: Blank page containing no extractable text or imagery.
- **FR-1.3**: Support configurable rasterization resolution (`--dpi`, default: 200) for OCR rendering.

### 4.2 Confidence Scoring and Normalization

- **FR-2.1**: Every word token must have a normalized confidence score strictly bounded between 0.0 and 1.0.
- **FR-2.2**: Digital vector text must be evaluated for encoding validity. Properly mapped Unicode characters receive a score of 1.0; replacement characters (`\ufffd`) or unmapped glyphs receive degraded scores.
- **FR-2.3**: OCR text must derive confidence from character classifier probabilities, normalized from integer ranges (0–100) to standard decimal floats (0.0–1.0).
- **FR-2.4**: Global document metrics must calculate total word count, mean confidence, minimum confidence, and low-confidence count based on a configurable threshold (`-t, --threshold`, default: 0.85).

### 4.3 Sub-Image Patch Preprocessing Engine (`FormPatchPreprocessor`)

- **FR-3.1**: When low-confidence tokens are detected on image-backed pages, the system must crop high-resolution sub-image bounding boxes with configurable padding (default: 6 points).
- **FR-3.2**: Implement a zero-dependency preprocessing pipeline using standard NumPy and Pillow operations.
- **FR-3.3**: Compute local contrast and Otsu thresholding with plateau resolution to distinguish foreground ink from background paper.
- **FR-3.4**: Detect and clip outer box boundaries and cell frames touching crop margins.
- **FR-3.5**: Detect and suppress horizontal baseline rules spanning $>50\%$ of cell width while preserving intersecting vertical character strokes.
- **FR-3.6**: Detect and remove vertical comb box divider ticks anchored to top or bottom baselines.
- **FR-3.7**: Produce a **Dual-View Multimodal Representation** for each reviewed token:
  - **View A (Raw Patch)**: Original color/grayscale crop preserving ink pressure and subtle stroke connectivity.
  - **View B (Enhanced Patch)**: Form-stripped crop with borders and comb ticks suppressed.

### 4.4 Adversarial Single-Judge Verification Engine

- **FR-4.1**: Integrate Gemini 3.8 Flash (`gemini-3.8-flash`) as the primary verification engine.
- **FR-4.2**: Support a configurable thinking budget (`--thinking-budget`, default: 2048 tokens, range: 0–8192) passed via `generationConfig.thinkingConfig.thinkingBudget`.
- **FR-4.3**: Implement a thinking-aware multi-part response parser that isolates internal reasoning traces (`thought: true`) from final structured JSON output.
- **FR-4.4**: Enforce an adversarial posture in the prompt instructions:
  - Presume the OCR engine is fallible on form elements.
  - Verify character ink strokes across both View A and View B.
  - Forbid guessing dictionary words without visible stroke evidence.
- **FR-4.5**: Enforce a 4-way decision taxonomy:
  - `action="correct"`, `verdict="correct_handwriting"`: Unambiguous handwriting strokes reveal the actual spelling.
  - `action="correct"`, `verdict="correct_form_artifact"`: Spurious comb ticks, brackets, or underlines are stripped.
  - `action="correct"`, `verdict="reject_form_noise"`: Pure line artifacts or specks are purged (`suggested_word=""`).
  - `action="approve"`, `verdict="approve_accurate"`: Token verified accurate despite low engine confidence.
  - `action="uncertain"`, `verdict="uncertain_illegible"`: Genuinely illegible handwriting flagged for human audit.

### 4.5 Interactive UI Dashboard

- **FR-5.1**: Generate a standalone single-file HTML bundle (`--html-output`) embedding all scripts, styles, and data. The bundle must function offline without external network requests.
- **FR-5.2**: Provide an interactive confidence threshold slider with instant visual highlighting of flagged tokens.
- **FR-5.3**: Render visual document page overlays with color-coded bounding boxes:
  - High confidence ($\ge$ threshold): Transparent/green outline.
  - Low confidence ($<$ threshold): Red highlight.
  - Human corrected: Purple highlight.
  - AI verified/corrected: Indigo highlight.
- **FR-5.4**: Include a Word Inspector card displaying token coordinates, confidence gauge, dual-patch visual preview (Raw vs. Form-Stripped), and manual text edit field.
- **FR-5.5**: Support dual correction workflows:
  - Option A (Staged Review Table): Interactive review queue with 1-click batch application.
  - Option B (Direct Auto-Apply): Direct token replacement with an undo snapshot stack.
- **FR-5.6**: Export schema-compliant JSON preserving all human and AI corrections and audit metrics.

---

## 5. Non-Functional Requirements

- **NFR-1 (Portability)**: Core extraction and preprocessing must run on standard Python 3.9+ environments with minimal foundational libraries (`pdfplumber`, `pypdf`, `pypdfium2`, `Pillow`, `numpy`).
- **NFR-2 (Privacy and Security)**: All processing occurs locally by default. When the LLM correction engine is invoked, only cropped sub-image word patches and localized text context windows are transmitted to the API endpoint. API keys are stored solely in local environment variables or browser session storage.
- **NFR-3 (Performance)**:
  - Digital vector pages must process in under 150 ms per page.
  - Scanned OCR pages must process in under 1.5 seconds per page at 200 DPI.
  - Standalone HTML dashboards must open and render instantaneously without browser freezing.
- **NFR-4 (Schema Compliance)**: Every JSON output must strictly validate against the project's JSON Schema (Draft 2020-12).

---

## 6. System Architecture and Data Flow

```mermaid
flowchart TD
    subgraph Ingestion
        A[PDF Input File] --> B[PDFConfidenceExtractor]
        B --> C{Page Type?}
        C -->|Digital| D[Vector Text Stream Extraction]
        C -->|Scanned / Hybrid| E[High-Res Page Rasterization]
        E --> F[OCR Engine: Tesseract / RapidOCR]
    end

    subgraph Confidence Scoring
        D --> G[Unicode Encoding Integrity Evaluator]
        F --> H[Classifier Softmax Probability Evaluator]
        G & H --> I[Coordinate Mapping & Normalization]
        I --> J[Threshold Comparator]
    end

    subgraph Low-Confidence Exception Handling
        J -->|Confidence >= Threshold| K[High-Confidence Word Stream]
        J -->|Confidence < Threshold| L[Sub-Image Bounding Box Cropper]
        L --> M[FormPatchPreprocessor: NumPy & Pillow]
        M --> M1[View A: Raw Context Patch]
        M --> M2[View B: Form-Stripped Enhanced Patch]
        M1 & M2 --> N[Adversarial Gemini 3.8 Flash Judge]
        N --> O[Thinking Trace Analysis]
        O --> P[Thinking-Aware Response Parser]
    end

    subgraph Output Generation
        K & P --> Q[Consolidated Document JSON]
        Q --> R[Schema Validator: schema.json]
        Q --> S[Interactive HTML Dashboard Generator]
    end
```

---

## 7. Data Output Specification

The primary output format is a structured JSON document conforming to `skills/pdf-extract-confidence/resources/schema.json`:

```json
{
  "metadata": {
    "filename": "document.pdf",
    "total_pages": 1,
    "extraction_engine": "hybrid_extractor",
    "timestamp_utc": "2026-09-17T18:00:00Z",
    "total_words": 142,
    "mean_confidence": 0.985,
    "min_confidence": 0.72,
    "low_confidence_count": 1,
    "low_confidence_threshold": 0.85,
    "llm_corrections_count": 1,
    "llm_approved_count": 0,
    "llm_model": "gemini-3.8-flash",
    "thinking_budget": 2048
  },
  "full_text": "Complete extracted plain text...",
  "pages": [
    {
      "page_number": 1,
      "page_type": "ocr",
      "width": 612.0,
      "height": 792.0,
      "word_count": 142,
      "mean_confidence": 0.985,
      "text": "Page text...",
      "words": [
        {
          "word": "Smith",
          "confidence": 1.0,
          "source": "ocr",
          "bbox": { "x0": 75.0, "top": 155.0, "x1": 115.0, "bottom": 175.0 },
          "original_word": "|Smith|",
          "suggested_word": "Smith",
          "llm_corrected": true,
          "correction_source": "gemini-3.8-flash",
          "correction_reason": "Adversarial Judge: Stripped form comb box divider tick artifact '|' from '|Smith|'."
        }
      ]
    }
  ],
  "low_confidence_words": [],
  "llm_suggestions": [
    {
      "page": 1,
      "word_index": 0,
      "original_word": "|Smith|",
      "suggested_word": "Smith",
      "action": "correct",
      "verdict": "correct_form_artifact",
      "form_artifacts_detected": ["comb_tick"],
      "confidence": 0.65,
      "reason": "Adversarial Judge: Stripped form comb box divider tick artifact '|' from '|Smith|'."
    }
  ]
}
```

---

## 8. Quality Assurance and Verification Strategy

1. **Automated Test Suite**:
   - Unit tests covering extraction modules, character encoding evaluators, and coordinate calculations.
   - Image preprocessing tests validating comb tick and border suppression on synthetic image buffers.
   - Multi-part API response tests validating separation of reasoning traces from structured JSON payloads.
   - Schema conformance tests asserting strict adherence to Draft 2020-12 specifications.
2. **Synthetic Document Testing**:
   - Generation of synthetic PDFs covering pure digital invoices, thermal receipts, hybrid stamp reports, and comb-box medical forms.
3. **Regression Testing**:
   - Continuous verification ensuring all existing test cases pass before deployment.
