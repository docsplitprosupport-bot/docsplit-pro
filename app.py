import io
import os
import re
import zipfile
import fitz  # PyMuPDF
from rapidocr_onnxruntime import RapidOCR
from fastapi import FastAPI, File, Form, UploadFile, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pypdf import PdfReader, PdfWriter

app = FastAPI()
ocr_engine = RapidOCR()

if os.path.isdir("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")

VALID_KEYS = {"PRO-CLIENT-01"}

# Prioritized list of common reference labels across packing lists, invoices, BOLs, and manifests
DEFAULT_REFERENCE_LABELS = [
    r"Customer\s*P\.?O\.?(?:\s*(?:No\.?|Number|#))?",
    r"Cust\.?\s*P\.?O\.?(?:\s*(?:No\.?|Number|#))?",
    r"Purchase\s*Order(?:\s*(?:No\.?|Number|#))?",
    r"P\.?O\.?\s*(?:No\.?|Number|#)",
    r"Reference\s*(?:No\.?|Number|#|ID|Code)?",
    r"Ref\.?\s*(?:No\.?|Number|#|ID|Code)",
    r"Order\s*(?:No\.?|Number|#|ID)",
    r"Invoice\s*(?:No\.?|Number|#)",
    r"Inv\.?\s*(?:No\.?|Number|#)",
    r"Shipment\s*(?:No\.?|Number|#|ID)",
    r"Waybill\s*(?:No\.?|Number|#)?",
    r"AWB\s*(?:No\.?|Number|#)?",
    r"BOL\s*(?:No\.?|Number|#)?",
    r"Bill\s*of\s*Lading\s*(?:No\.?|Number|#)?",
    r"Consignment\s*(?:No\.?|Number|#)?",
    r"Docket\s*(?:No\.?|Number|#)?",
]


def extract_page_text_ordered(fitz_page):
    """
    Extracts text sorted visually (top-to-bottom, left-to-right) so table columns
    stay aligned with their values. Falls back to OCR for scanned image PDFs.
    """
    words = fitz_page.get_text("words")
    if words and len(words) >= 5:
        words.sort(key=lambda w: (round(w[1] / 6), w[0]))
        lines = []
        current_y = None
        current_line = []
        for w in words:
            if current_y is None or abs(w[1] - current_y) <= 6:
                current_line.append(w)
                if current_y is None:
                    current_y = w[1]
            else:
                current_line.sort(key=lambda item: item[0])
                lines.append(" ".join(item[4] for item in current_line))
                current_line = [w]
                current_y = w[1]
        if current_line:
            current_line.sort(key=lambda item: item[0])
            lines.append(" ".join(item[4] for item in current_line))
        return "\n".join(lines)

    plain = fitz_page.get_text("text") or ""
    if len(plain.strip()) >= 15:
        return plain

    pix = fitz_page.get_pixmap(dpi=200)
    result, _ = ocr_engine(pix.tobytes("png"))
    if result:
        return "\n".join([line[1] for line in result])
    return ""


def extract_matches_with_label_regex(text, label_regex):
    """
    Finds alphanumeric reference codes (containing at least one digit, length >= 3)
    immediately following the given label regex on the same or next line.
    """
    pattern = rf"(?:{label_regex})\s*[:#=-]?\s*(?=[A-Za-z0-9._/-]*\d)([A-Za-z0-9._/-]{{3,}})"
    matches = re.findall(pattern, text, re.IGNORECASE)

    seen = set()
    ordered = []
    for m in matches:
        clean = m.strip().strip(".,;:/-")
        # Skip pure date patterns like 12/09/2026 or 2026-12-09
        if re.fullmatch(r"\d{1,4}[/-]\d{1,2}[/-]\d{2,4}", clean):
            continue
        if len(clean) >= 3 and clean.upper() not in seen:
            seen.add(clean.upper())
            ordered.append(clean)
    return ordered


def find_references_on_page(text, custom_keyword=""):
    """
    If a custom keyword is entered (other than 'Auto' / blank), searches for that
    keyword first. Otherwise, automatically tries all standard reference labels
    in priority order until it finds matches on the page.
    """
    kw = (custom_keyword or "").strip()
    is_auto = not kw or kw.lower() in {"auto", "auto-detect", "auto detect", "any"}

    if not is_auto:
        kw_parts = [re.escape(part) for part in kw.split()]
        custom_regex = r"\s*".join(kw_parts)
        found = extract_matches_with_label_regex(text, custom_regex)
        if found:
            return found

    # Auto-detect across standard reference labels
    for label_regex in DEFAULT_REFERENCE_LABELS:
        found = extract_matches_with_label_regex(text, label_regex)
        if found:
            return found

    return []


@app.get("/", response_class=HTMLResponse)
async def home():
    html_path = "templates/index.html" if os.path.exists("templates/index.html") else "index.html"
    with open(html_path, "r", encoding="utf-8") as f:
        return f.read()


@app.post("/split")
async def split_pdf(
    file: UploadFile = File(...),
    keyword: str = Form("Auto-Detect"),
    suffix: str = Form("_PL"),
    license_key: str = Form("")
):
    pdf_bytes = await file.read()
    if not pdf_bytes:
        raise HTTPException(status_code=400, detail="Uploaded PDF file is empty.")

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        if reader.is_encrypted:
            reader.decrypt("")
        fitz_doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not read PDF: {str(e)}")

    key = license_key.strip()
    if len(reader.pages) > 5 and key not in VALID_KEYS:
        raise HTTPException(
            status_code=403,
            detail=f"Free tier is limited to 5 pages (your file has {len(reader.pages)} pages). Enter a valid Pro License Key."
        )

    po_groups = []
    current_ref = "UNKNOWN"

    for page_idx in range(len(reader.pages)):
        text = extract_page_text_ordered(fitz_doc[page_idx])
        found_refs = find_references_on_page(text, keyword)

        if not found_refs:
            # Continuation page with no new reference -> attach to current reference
            if po_groups and po_groups[-1][0] == current_ref:
                po_groups[-1][1].append(reader.pages[page_idx])
            else:
                po_groups.append((current_ref, [reader.pages[page_idx]]))
        elif len(found_refs) == 1:
            current_ref = found_refs[0]
            if po_groups and po_groups[-1][0] == current_ref:
                po_groups[-1][1].append(reader.pages[page_idx])
            else:
                po_groups.append((current_ref, [reader.pages[page_idx]]))
        else:
            # Multiple distinct references on the same physical page
            for ref in found_refs:
                current_ref = ref
                if po_groups and po_groups[-1][0] == current_ref:
                    po_groups[-1][1].append(reader.pages[page_idx])
                else:
                    po_groups.append((current_ref, [reader.pages[page_idx]]))

    zip_buffer = io.BytesIO()
    used_names = {}
    clean_suffix = re.sub(r'[\\/*?:"<>|]', "", suffix or "")

    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for ref_num, pages in po_groups:
            clean_ref = re.sub(r'[\\/*?:"<>|]', "_", ref_num)
            base_name = f"{clean_ref}{clean_suffix}"
            count = used_names.get(base_name, 0)
            used_names[base_name] = count + 1
            filename = f"{base_name}.pdf" if count == 0 else f"{base_name}_{count}.pdf"

            writer = PdfWriter()
            for p in pages:
                writer.add_page(p)

            out_pdf = io.BytesIO()
            writer.write(out_pdf)
            zf.writestr(filename, out_pdf.getvalue())

    zip_buffer.seek(0)
    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="split_documents.zip"'}
    )
