"""
Document Evidence Extraction Agent
Track 2: Evidence Collection & Extraction — SAAF Hackathon #3
"""

import anthropic
import base64
import io
import json
import sys
from pathlib import Path

try:
    from pdf2image import convert_from_path
    PDF2IMAGE_AVAILABLE = True
except ImportError:
    PDF2IMAGE_AVAILABLE = False

try:
    import pdfplumber
    PDFPLUMBER_AVAILABLE = True
except ImportError:
    PDFPLUMBER_AVAILABLE = False

EXTRACTION_SYSTEM_PROMPT = """You are an audit document extraction specialist.
Given a document image or PDF page, extract all audit-relevant information.
For each extracted item, provide:
1. The exact quoted text from the document
2. The page number and section where it appears
3. The control criterion it relates to (if identifiable)
4. A confidence score (High / Medium / Low) for each extraction

Extract: policy name, version number, effective date, responsible owner,
control statements, exceptions, approval signatures, and review dates.
Do not paraphrase — always quote directly. Flag any sections that are
illegible or ambiguous.

Always respond with valid JSON only. No markdown, no explanation outside the JSON.
Schema: {"extractions": [...], "gaps": [...], "page": <int>}"""

FRAMEWORK_REFS = {
    "ISO27001": "ISO 27001",
    "DORA": "DORA",
    "IIA": "IIA IPPF 2310",
}


def is_scanned_pdf(pdf_path: Path) -> bool:
    if not PDFPLUMBER_AVAILABLE:
        return True
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages[:2]:
            if page.extract_text():
                return False
    return True


def extract_pages_as_images(pdf_path: Path) -> list:
    if not PDF2IMAGE_AVAILABLE:
        print("  [!] pdf2image not installed — install poppler and run: pip install pdf2image")
        return []
    return convert_from_path(pdf_path, dpi=200)


def extract_digital_pdf(pdf_path: Path) -> list[dict]:
    """Extract text/tables from a digital (machine-readable) PDF using pdfplumber."""
    pages_text = []
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages):
            text = page.extract_text() or ""
            tables = page.extract_tables() or []
            pages_text.append({"page": i + 1, "text": text, "tables": tables})
    return pages_text


def call_claude_vision(client: anthropic.Anthropic, page_img, page_num: int, framework: str) -> dict:
    buf = io.BytesIO()
    page_img.save(buf, format="PNG")
    img_b64 = base64.standard_b64encode(buf.getvalue()).decode()

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=2048,
        system=EXTRACTION_SYSTEM_PROMPT,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": img_b64}
                },
                {
                    "type": "text",
                    "text": (
                        f"Extract all audit-relevant information from page {page_num}. "
                        f"Map to {FRAMEWORK_REFS.get(framework, framework)} controls where applicable. "
                        "Return JSON with fields: extractions[], gaps[], page."
                    )
                }
            ]
        }]
    )
    try:
        return json.loads(response.content[0].text)
    except json.JSONDecodeError:
        return {"extractions": [], "gaps": [], "page": page_num, "parse_error": response.content[0].text[:200]}


def call_claude_text(client: anthropic.Anthropic, page_data: dict, framework: str) -> dict:
    text_content = f"Page {page_data['page']} text:\n{page_data['text']}"
    if page_data["tables"]:
        text_content += f"\n\nTables found: {json.dumps(page_data['tables'])}"

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=2048,
        system=EXTRACTION_SYSTEM_PROMPT,
        messages=[{
            "role": "user",
            "content": (
                f"{text_content}\n\n"
                f"Extract all audit-relevant information from page {page_data['page']}. "
                f"Map to {FRAMEWORK_REFS.get(framework, framework)} controls where applicable. "
                "Return JSON with fields: extractions[], gaps[], page."
            )
        }]
    )
    try:
        return json.loads(response.content[0].text)
    except json.JSONDecodeError:
        return {"extractions": [], "gaps": [], "page": page_data["page"]}


def merge_extractions(pages: list[dict], doc_name: str) -> dict:
    merged = {
        "document": doc_name,
        "effective_date": None,
        "owner": None,
        "controls": [],
        "gaps": [],
        "pages_processed": len(pages),
    }
    for page in pages:
        for item in page.get("extractions", []):
            item.setdefault("page", page.get("page"))
            merged["controls"].append(item)
        merged["gaps"].extend(page.get("gaps", []))
    return merged


def extract_document(pdf_path: Path, framework: str = "ISO27001") -> dict:
    client = anthropic.Anthropic()
    doc_name = pdf_path.stem
    print(f"\n[+] Extracting: {pdf_path.name} (framework: {framework})")

    scanned = is_scanned_pdf(pdf_path)
    print(f"    Type: {'scanned' if scanned else 'digital'}")

    page_results = []

    if scanned:
        pages = extract_pages_as_images(pdf_path)
        if not pages:
            return {"error": "Could not extract pages — install poppler for scanned PDF support"}
        print(f"    Pages: {len(pages)}")
        for i, page_img in enumerate(pages):
            print(f"    Processing page {i + 1}/{len(pages)}...", end=" ", flush=True)
            result = call_claude_vision(client, page_img, i + 1, framework)
            page_results.append(result)
            print(f"done ({len(result.get('extractions', []))} extractions)")
    else:
        pages_text = extract_digital_pdf(pdf_path)
        print(f"    Pages: {len(pages_text)}")
        for page_data in pages_text:
            print(f"    Processing page {page_data['page']}/{len(pages_text)}...", end=" ", flush=True)
            result = call_claude_text(client, page_data, framework)
            page_results.append(result)
            print(f"done ({len(result.get('extractions', []))} extractions)")

    return merge_extractions(page_results, doc_name)


def save_output(result: dict, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / f"{result['document']}-extracted.json"
    out_file.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return out_file


def print_summary(result: dict):
    print(f"\n{'='*60}")
    print(f"Document : {result.get('document')}")
    print(f"Controls : {len(result.get('controls', []))}")
    print(f"Gaps     : {len(result.get('gaps', []))}")
    print(f"Pages    : {result.get('pages_processed', 0)}")
    if result.get("controls"):
        print("\nTop extractions:")
        for ctrl in result["controls"][:3]:
            conf = ctrl.get("confidence", "?")
            ref = ctrl.get("iso_ref") or ctrl.get("control_ref") or ""
            stmt = str(ctrl.get("statement", ""))[:80]
            print(f"  [{conf}] {ref} — {stmt}")
    if result.get("gaps"):
        print("\nGaps detected:")
        for gap in result["gaps"][:3]:
            print(f"  [!] {gap.get('iso_ref', '?')} — {gap.get('description', '')[:80]}")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="SAAF Evidence Extraction Agent")
    parser.add_argument("pdf", help="Path to PDF file")
    parser.add_argument("--framework", default="ISO27001", choices=["ISO27001", "DORA", "IIA"],
                        help="Control framework to map against (default: ISO27001)")
    parser.add_argument("--output-dir", default="outputs/extracted", help="Output directory for JSON results")
    parser.add_argument("--evidence-type", default="policy", choices=["policy", "xai", "config"],
                        help="Evidence type hint (default: policy)")
    args = parser.parse_args()

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(f"[ERROR] File not found: {pdf_path}")
        sys.exit(1)

    result = extract_document(pdf_path, framework=args.framework)
    out_file = save_output(result, Path(args.output_dir))
    print_summary(result)
    print(f"\n[+] Output saved: {out_file}")


if __name__ == "__main__":
    main()
