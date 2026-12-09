import io
import os
import re
import zipfile
from fastapi import FastAPI, File, Form, UploadFile, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pypdf import PdfReader, PdfWriter

app = FastAPI()

if os.path.isdir("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")

VALID_KEYS = {"PRO-CLIENT-01"}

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
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not read PDF: {str(e)}")

    key = license_key.strip()
    if len(reader.pages) > 5 and key not in VALID_KEYS:
        raise HTTPException(
            status_code=403,
            detail=f"Free tier is limited to 5 pages (your file has {len(reader.pages)} pages). Enter a valid Pro License Key."
        )

    # Print Page 1 raw text to terminal so we can see the exact layout
    page1_text = reader.pages[0].extract_text() or ""
    print("\n================ PAGE 1 TEXT ================")
    print(page1_text[:1500])
    print("=============================================\n")

    escaped_kw = re.escape(keyword.strip())
    # Bridges across up to 120 characters (newlines/table headers) to find the first code containing digits
    pattern = rf"{escaped_kw}[\s\S]{{0,120}}?(?<![A-Za-z0-9._-])(?=[A-Za-z0-9._-]*\d)([A-Za-z0-9._-]{{4,}})"

    po_groups = []
    current_po = "UNKNOWN"

    for page_idx, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            current_po = match.group(1).strip()
            print(f"Page {page_idx}: Found -> {current_po}")
        else:
            print(f"Page {page_idx}: Not found -> staying with {current_po}")

        if po_groups and po_groups[-1][0] == current_po:
            po_groups[-1][1].append(page)
        else:
            po_groups.append((current_po, [page]))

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
