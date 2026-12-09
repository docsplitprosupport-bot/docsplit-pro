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

def extract_page_text(pypdf_page, fitz_page):
    # 1. Try normal digital text extraction first
    text = pypdf_page.extract_text() or ""
    if len(text.strip()) >= 15:
        return text

    # 2. Fallback to OCR if the page is a scanned image
    pix = fitz_page.get_pixmap(dpi=200)
    img_bytes = pix.tobytes("png")
    result, _ = ocr_engine(img_bytes)
    if result:
        return "\n".join([line[1] for line in result])
    return ""

@app.get("/", response_class=HTMLResponse)
async def home():
    html_path = "templates/index.html" if os.path.exists("templates/index.html") else "index.html"
    with open(html_path, "r", encoding="utf-8") as f:
        return f.read()

@app.post("/split")
async def split_pdf(
    file: UploadFile = File(...),
    keyword: str = Form("Customer PO"),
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

    # Allow flexible spacing between words in the keyword (e.g., "Customer PO" or "CustomerPO")
    kw_parts = [re.escape(part) for part in keyword.strip().split()]
    flexible_kw = r"\s*".join(kw_parts)
    pattern = rf"{flexible_kw}[\s\S]{{0,120}}?(?<![A-Za-z0-9._-])(?=[A-Za-z0-9._-]*\d)([A-Za-z0-9._-]{{4,}})"

    po_groups = []
    current_po = "UNKNOWN"

    for page_idx in range(len(reader.pages)):
        text = extract_page_text(reader.pages[page_idx], fitz_doc[page_idx])

        if page_idx == 0:
            print("\n================ PAGE 1 DETECTED TEXT ================")
            print(text[:1500])
            print("======================================================\n")

        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            current_po = match.group(1).strip()
            print(f"Page {page_idx + 1}: Matched PO -> {current_po}")
        else:
            print(f"Page {page_idx + 1}: No match (staying with -> {current_po})")

        if po_groups and po_groups[-1][0] == current_po:
            po_groups[-1][1].append(reader.pages[page_idx])
        else:
            po_groups.append((current_po, [reader.pages[page_idx]]))

    zip_buffer = io.BytesIO()
    used_names = {}

    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for po_num, pages in po_groups:
            clean_po = re.sub(r'[\\/*?:"<>|]', "", po_num)
            base_name = f"{clean_po}{suffix}"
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
        headers={"Content-Disposition": 'attachment; filename="split_pos.zip"'}
    )
