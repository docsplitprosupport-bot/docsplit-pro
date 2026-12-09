import io
import os
import re
import zipfile
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pypdf import PdfReader, PdfWriter

app = FastAPI(title="DocSplit Pro — PO & Invoice PDF Splitter")

if os.path.isdir("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")

FREE_PAGE_LIMIT = 5


def get_valid_keys() -> set[str]:
    """Reads comma-separated Pro license keys from the environment."""
    raw = os.getenv("PRO_LICENSE_KEYS", "DEMO-PRO-2026")
    return {k.strip().upper() for k in raw.split(",") if k.strip()}


def build_po_pattern(keyword: str) -> re.Pattern:
    clean_kw = re.escape(keyword.strip()).replace(r"\ ", r"\s*")
    return re.compile(
        rf"\b{clean_kw}\s*[:#-]?\s*([A-Za-z0-9][A-Za-z0-9-]*)",
        re.IGNORECASE,
    )


def split_pdf_in_memory(
    pdf_bytes: bytes, keyword: str, suffix: str, is_pro: bool
) -> tuple[bytes, int, list[str]]:
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid or unreadable PDF: {exc}")

    total_pages = len(reader.pages)
    if total_pages == 0:
        raise HTTPException(status_code=400, detail="The uploaded PDF has 0 pages.")

    if not is_pro and total_pages > FREE_PAGE_LIMIT:
        raise HTTPException(
            status_code=402,
            detail=(
                f"Free plan supports up to {FREE_PAGE_LIMIT} pages per batch "
                f"(your file has {total_pages} pages). Upgrade to Pro for unlimited pages."
            ),
        )

    pattern = build_po_pattern(keyword)
    po_writers: dict[str, PdfWriter] = {}
    current_id = "UNKNOWN"

    for page in reader.pages:
        text = page.extract_text() or ""
        match = pattern.search(text)
        if match:
            current_id = match.group(1).strip()

        if current_id not in po_writers:
            po_writers[current_id] = PdfWriter()
        po_writers[current_id].add_page(page)

    clean_suffix = suffix.strip()
    zip_buf = io.BytesIO()
    filenames: list[str] = []

    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for doc_id, writer in po_writers.items():
            page_buf = io.BytesIO()
            writer.write(page_buf)
            filename = f"{doc_id}{clean_suffix}.pdf"
            filenames.append(filename)
            zf.writestr(filename, page_buf.getvalue())

    zip_buf.seek(0)
    return zip_buf.getvalue(), total_pages, filenames


@app.get("/")
async def home():
    html_path = os.path.join("templates", "index.html")
    if not os.path.exists(html_path):
        return HTMLResponse("<h3>Missing templates/index.html</h3>", status_code=500)
    return FileResponse(html_path)


@app.post("/api/split")
async def split_endpoint(
    file: UploadFile = File(...),
    keyword: str = Form("Customer PO"),
    suffix: str = Form("_PL"),
    license_key: str = Form(""),
):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a valid .pdf file.")

    if not keyword.strip():
        raise HTTPException(status_code=400, detail="Split keyword cannot be empty.")

    cleaned_key = license_key.strip().upper()
    is_pro = bool(cleaned_key and cleaned_key in get_valid_keys())

    if cleaned_key and not is_pro:
        raise HTTPException(
            status_code=401,
            detail="Invalid Pro License Key. Clear the key field to use the 5-page free tier, or check your key.",
        )

    pdf_bytes = await file.read()
    zip_bytes, total_pages, filenames = split_pdf_in_memory(
        pdf_bytes, keyword, suffix, is_pro
    )

    headers = {
        "Content-Disposition": 'attachment; filename="Split_PO_Documents.zip"',
        "X-Split-Count": str(len(filenames)),
        "X-Total-Pages": str(total_pages),
        "X-Generated-Files": ", ".join(filenames[:25]),
    }

    return StreamingResponse(
        io.BytesIO(zip_bytes),
        media_type="application/zip",
        headers=headers,
    )
