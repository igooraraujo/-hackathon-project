"""
SAAF Audit Document Checker — Web Interface
"""

import json
import os
import re
from pathlib import Path

import anthropic
from flask import Flask, render_template, request, jsonify
from werkzeug.utils import secure_filename

try:
    import pdfplumber
    PDFPLUMBER_AVAILABLE = True
except ImportError:
    PDFPLUMBER_AVAILABLE = False

app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = "uploads"
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024

Path("uploads").mkdir(exist_ok=True)
Path("outputs/extracted").mkdir(parents=True, exist_ok=True)

FRAMEWORKS = {
    "ISO27001": "ISO 27001:2022",
    "DORA": "DORA (Digital Operational Resilience Act)",
    "IIA": "IIA IPPF 2310",
    "GDPR": "GDPR",
    "SOC2": "SOC 2",
    "NIS2": "NIS2 Directive",
}

SYSTEM_PROMPT = """You are a senior internal auditor and compliance specialist.
You receive a document and a specific audit question from an auditor.
Your job is to analyse the document against that question and produce a structured audit result.

You must respond with valid JSON only — no markdown, no explanation outside the JSON.

Schema:
{
  "summary": "One sentence summary of what the document is about",
  "reasoning": "2-4 sentences explaining how you analysed the document against the question",
  "confidence": <integer 0-100>,
  "confidence_label": "High" | "Medium" | "Low",
  "frameworks_referenced": ["list of framework references found or relevant"],
  "findings": [
    {
      "title": "Short finding title",
      "description": "What was found or is missing",
      "severity": "High" | "Medium" | "Low",
      "page_reference": "Page X" or null
    }
  ],
  "conclusion": "Overall audit conclusion — pass, partial, or fail and why"
}

Confidence rules:
- High (green): document clearly addresses the question with strong evidence
- Medium (yellow): document partially addresses the question or evidence is ambiguous
- Low (red): document does not address the question or key controls are missing

Always quote directly from the document when possible. Never fabricate content."""


def extract_text_from_pdf(pdf_path: Path) -> str:
    if not PDFPLUMBER_AVAILABLE:
        return "[pdfplumber not available — install it to extract PDF text]"
    text = ""
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages):
            page_text = page.extract_text()
            if page_text:
                text += f"\n--- Page {i+1} ---\n{page_text}"
    return text or "[No extractable text found in document]"


def analyse_document(pdf_path: Path, question: str, context: str, frameworks: list) -> dict:
    doc_text = extract_text_from_pdf(pdf_path)
    framework_names = [FRAMEWORKS.get(f, f) for f in frameworks]

    user_message = f"""Document content:
{doc_text[:12000]}

Auditor's question / what to check:
{question}

Additional context / what the auditor expects:
{context if context else "No additional context provided."}

Frameworks to consider in this check:
{', '.join(framework_names) if framework_names else 'No specific framework selected'}

Analyse the document and return your structured audit result as JSON."""

    client = anthropic.Anthropic()
    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=2000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_message}]
    )

    raw = response.content[0].text.strip()
    # Strip markdown code fences if present
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    result = json.loads(raw)
    result["document"] = pdf_path.stem
    result["frameworks_selected"] = framework_names
    return result


def mock_analyse(doc_name: str, question: str, frameworks: list) -> dict:
    framework_names = [FRAMEWORKS.get(f, f) for f in frameworks]
    return {
        "_mock": True,
        "document": doc_name,
        "summary": "Information Security Policy v2.3 covering access management, change control, and business continuity.",
        "reasoning": (
            f"The document was analysed against the question: '{question}'. "
            "The policy contains explicit controls for quarterly access reviews and privileged account provisioning. "
            "However, the leaver process for privileged accounts is not addressed, creating a gap against the selected frameworks. "
            "Confidence is medium because partial evidence was found but key controls are missing."
        ),
        "confidence": 62,
        "confidence_label": "Medium",
        "frameworks_selected": framework_names,
        "frameworks_referenced": framework_names[:2] if framework_names else ["ISO 27001:2022"],
        "findings": [
            {
                "title": "Quarterly access review control present",
                "description": "Page 4 states: 'All user accounts must be reviewed quarterly by the account owner.' This directly addresses the question.",
                "severity": "Low",
                "page_reference": "Page 4"
            },
            {
                "title": "Leaver process not covered for privileged accounts",
                "description": "No control found for removal of privileged access rights upon employee termination. This is a gap against ISO 27001 A.5.18.",
                "severity": "High",
                "page_reference": None
            },
            {
                "title": "Patch management timeline undefined",
                "description": "The policy references patch management but does not define timelines for critical vulnerabilities.",
                "severity": "Medium",
                "page_reference": "Page 9"
            }
        ],
        "conclusion": "Partial pass. The document addresses core access management controls but has a high-severity gap in the leaver process for privileged accounts. Recommend follow-up testing."
    }


@app.route("/")
def index():
    return render_template("index.html", frameworks=FRAMEWORKS)


@app.route("/analyse", methods=["POST"])
def analyse():
    if "pdf" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    file = request.files["pdf"]
    question = request.form.get("question", "").strip()
    context = request.form.get("context", "").strip()
    frameworks = request.form.getlist("frameworks")

    if not file.filename or not file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Please upload a PDF file"}), 400
    if not question:
        return jsonify({"error": "Please enter what you want to check"}), 400

    filename = secure_filename(file.filename)
    pdf_path = Path(app.config["UPLOAD_FOLDER"]) / filename
    file.save(pdf_path)

    mock_mode = not os.environ.get("ANTHROPIC_API_KEY")

    try:
        if mock_mode:
            result = mock_analyse(pdf_path.stem, question, frameworks)
        else:
            result = analyse_document(pdf_path, question, context, frameworks)

        out_path = Path("outputs/extracted") / f"{pdf_path.stem}-audit.json"
        out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        if pdf_path.exists():
            pdf_path.unlink()


if __name__ == "__main__":
    app.run(debug=True, port=5000)
