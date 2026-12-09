@app.post("/split")
async def split_pdf(
    file: UploadFile = File(...),
    keyword: str = Form("Customer PO"),
    suffix: str = Form("_PL"),
    license_key: str = Form("")
):
    # 1. Check both extension and content_type (handles drag-and-drop octet-stream)
    filename = (file.filename or "").lower()
    if not filename.endswith(".pdf") and file.content_type != "application/pdf":
        raise HTTPException(status_code=400, detail="Please upload a valid .pdf file.")

    # 2. Read bytes once and verify the file isn't empty
    pdf_bytes = await file.read()
    if not pdf_bytes:
        raise HTTPException(status_code=400, detail="Uploaded PDF file is empty (0 bytes).")

    # 3. Parse PDF with strict=False to tolerate minor ERP formatting quirks
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        if reader.is_encrypted:
            reader.decrypt("")  # Unlock PDFs with blank user password
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not read PDF: {str(e)}")
