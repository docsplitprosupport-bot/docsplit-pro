import io
import os
import re
import traceback
import zipfile
from collections import Counter
from typing import List, Optional

import fitz  # PyMuPDF
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pypdf import PdfReader, PdfWriter

app = FastAPI(title="DocSplit Pro")
templates = Jinja2Templates(directory="templates")

FREE_PAGE_LIMIT = 5
VALID_KEYS = {
    k.strip().upper()
    for k in os.getenv("PRO_LICENSE_KEYS", "PRO-YR-2026,PRO-30D-2026,PRO-TRIAL-01").split(",")
    if k.strip()
}

COMMON_LABEL_CANDIDATES = [
    "Customer PO",
    "PO Number",
    "PO #",
    "P.O.",
    "PO",
    "Order Number",
    "Order #",
    "Invoice Number",
    "Invoice #",
    "BOL",
    "Waybill",
    "Shipment ID",
    "Reference",
]


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\r\n\t]+', "_", name).strip(" ._")
    return cleaned[:80] if cleaned else "UNNAMED"


def extract_pages_text(pdf_bytes: bytes) -> List[str]:
    """Primary extraction via PyMuPDF with automatic pypdf fallback."""
    texts: List[str] = []
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        for page in doc:
            texts.append(page.get_text("text") or "")
        doc.close()
        if any(t.strip() for t in texts):
            return texts
    except Exception:
        pass

    reader = PdfReader(io.BytesIO(pdf_bytes))
    return [(page.extract_text() or "") for page in reader.pages]


def detect_labels_in_text(sample_text: str) -> List[str]:
    found = []
    for candidate in COMMON_LABEL_CANDIDATES:
        pattern = re.compile(rf"(?i)\b{re.escape(candidate)}\b\s*[:#\-]?\s*([A-Za-z0-9\-_/]+)")
        if pattern.search(sample_text):
            found.append(candidate)
    return found[:6]


def extract_value_for_label(text: str, label: str) -> Optional[str]:
    if not label.strip():
        return None
    pattern = re.compile(
        rf"(?i){re.escape(label.strip())}\s*[:#\-]?\s*([A-Za-z0-9][A-Za-z0-9\-_/]{{1,40}})"
    )
    match = pattern.search(text)
    if match:
        return sanitize_filename(match.group(1))
    return None


def build_split_plan(
    page_texts: List[str],
    mode: str,
    label: str,
    prefix: str,
    suffix: str,
    merge_duplicates: bool,
    base_name: str,
):
    groups = []
    seen_counts: Counter = Counter()

    if mode == "every_page":
        for idx in range(len(page_texts)):
            raw_name = f"{prefix}{base_name}_page_{idx + 1:03d}{suffix}"
            groups.append({"filename": f"{sanitize_filename(raw_name)}.pdf", "pages": [idx]})
        return groups

    # mode == "by_label"
    current_key: Optional[str] = None
    current_pages: List[int] = []

    for idx, text in enumerate(page_texts):
        matched_val = extract_value_for_label(text, label)
        if matched_val:
            if merge_duplicates and current_key == matched_val:
                current_pages.append(idx)
            else:
                if current_pages:
                    groups.append((current_key, current_pages))
                current_key = matched_val
                current_pages = [idx]
        else:
            if current_pages:
                current_pages.append(idx)
            else:
                current_key = f"UNMATCHED_P{idx + 1}"
                current_pages = [idx]

    if current_pages:
        groups.append((current_key, current_pages))

    # Merge non-adjacent duplicate POs if merge_duplicates is True
    if merge_duplicates:
        merged_map = {}
        ordered_keys = []
        for key, pages in groups:
            if key not in merged_map:
                merged_map[key] = []
                ordered_keys.append(key)
            merged_map[key].extend(pages)
        groups = [(k, merged_map[k]) for k in ordered_keys]

    final_plan = []
    for key, pages in groups:
        seen_counts[key] += 1
        dup_tag = f"_{seen_counts[key]}" if (not merge_duplicates and seen_counts[key] > 1) else ""
        full_name = sanitize_filename(f"{prefix}{key}{dup_tag}{suffix}")
        final_plan.append({"filename": f"{full_name}.pdf", "pages": pages})

    return final_plan


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/api/preview")
async def preview_pdf(
    file: UploadFile = File(...),
    mode: str = Form("by_label"),
    label: str = Form("Customer PO"),
    prefix: str = Form(""),
    suffix: str = Form(""),
    merge_duplicates: bool = Form(True),
):
    try:
        pdf_bytes = await file.read()
        if not pdf_bytes:
            return JSONResponse(status_code=400, content={"code": "ERR_EMPTY_FILE", "detail": "Uploaded PDF is empty."})

        page_texts = extract_pages_text(pdf_bytes)
        total_pages = len(page_texts)
        has_text = any(t.strip() for t in page_texts)

        if not has_text:
            return JSONResponse(
                status_code=422,
                content={
                    "code": "ERR_SCANNED_PDF",
                    "detail": "This PDF appears to be a scanned image with no selectable text layer. Use 'Split Every Page' mode or export a text-based PDF from your WMS/ERP.",
                    "total_pages": total_pages,
                    "detected_labels": [],
                },
            )

        detected_labels = detect_labels_in_text("\n".join(page_texts[:3]))
        active_label = label.strip() or (detected_labels[0] if detected_labels else "Customer PO")
        base_name = sanitize_filename(os.path.splitext(file.filename or "document")[0])

        plan = build_split_plan(page_texts, mode, active_label, prefix, suffix, merge_duplicates, base_name)
        matched_count = sum(1 for item in plan if not item["filename"].startswith("UNMATCHED_"))

        return {
            "total_pages": total_pages,
            "free_limit": FREE_PAGE_LIMIT,
            "requires_pro": total_pages > FREE_PAGE_LIMIT,
            "detected_labels": detected_labels,
            "active_label": active_label,
            "matched_count": matched_count,
            "preview": [
                {
                    "filename": item["filename"],
                    "pages": f"Page {item['pages'][0] + 1}" if len(item["pages"]) == 1 else f"Pages {item['pages'][0] + 1}–{item['pages'][-1] + 1}",
                }
                for item in plan[:8]
            ],
            "total_files": len(plan),
        }
    except Exception as exc:
        print("PREVIEW_ERROR:", traceback.format_exc())
        return JSONResponse(
            status_code=500,
            content={"code": "ERR_SERVER", "detail": f"Could not read PDF: {str(exc)}"},
        )


@app.post("/api/split")
async def split_pdf(
    file: UploadFile = File(...),
    mode: str = Form("by_label"),
    label: str = Form("Customer PO"),
    prefix: str = Form(""),
    suffix: str = Form(""),
    merge_duplicates: bool = Form(True),
    license_key: str = Form(""),
):
    try:
        pdf_bytes = await file.read()
        if not pdf_bytes:
            raise HTTPException(status_code=400, detail="Uploaded PDF is empty.")

        page_texts = extract_pages_text(pdf_bytes)
        total_pages = len(page_texts)

        is_pro = license_key.strip().upper() in VALID_KEYS
        if total_pages > FREE_PAGE_LIMIT and not is_pro:
            return JSONResponse(
                status_code=403,
                content={
                    "code": "ERR_PAGE_LIMIT",
                    "detail": f"This PDF has {total_pages} pages (Free tier supports up to {FREE_PAGE_LIMIT} pages). Enter a Pro License Key to split unlimited pages.",
                },
            )

        if mode == "by_label" and not any(t.strip() for t in page_texts):
            return JSONResponse(
                status_code=422,
                content={
                    "code": "ERR_SCANNED_PDF",
                    "detail": "No selectable text found (scanned image PDF). Switch mode to 'Split Every Page' or use a digital PDF.",
                },
            )

        base_name = sanitize_filename(os.path.splitext(file.filename or "document")[0])
        plan = build_split_plan(page_texts, mode, label, prefix, suffix, merge_duplicates, base_name)

        reader = PdfReader(io.BytesIO(pdf_bytes))
        zip_buffer = io.BytesIO()

        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in plan:
                writer = PdfWriter()
                for page_idx in item["pages"]:
                    writer.add_page(reader.pages[page_idx])
                pdf_out = io.BytesIO()
                writer.write(pdf_out)
                zf.writestr(item["filename"], pdf_out.getvalue())

        zip_buffer.seek(0)
        return StreamingResponse(
            zip_buffer,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{base_name}_split.zip"'},
        )
    except HTTPException as he:
        return JSONResponse(status_code=he.status_code, content={"code": "ERR_INPUT", "detail": he.detail})
    except Exception as exc:
        print("SPLIT_ERROR:", traceback.format_exc())
        return JSONResponse(
            status_code=500,
            content={"code": "ERR_SERVER", "detail": f"Split failed: {str(exc)}"},
        )
