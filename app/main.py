from io import BytesIO, StringIO
import csv
import re

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

app = FastAPI(title="BEU Result Hub", version="0.2.0")
app.mount("/static", StaticFiles(directory="app/static"), name="static")

REGISTRATION_PATTERN = re.compile(r"^\\d{11}$")
MAX_UPLOAD_BYTES = 5 * 1024 * 1024

@app.get("/", response_class=HTMLResponse)
def home():
    with open("app/static/index.html", encoding="utf-8") as f:
        return f.read()

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "BEU Result Hub"}

@app.get("/api/config")
def config():
    return {
        "college": "Saharsa College of Engineering",
        "college_code": "132",
        "batch": "2024-2028",
        "semesters": list(range(1, 9)),
        "source_status": "not_connected",
        "notice": "BEU result retrieval is not connected. Only authorized uploaded data can be processed."
    }

async def read_csv(file: UploadFile):
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "CSV file exceeds 5 MB.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "Please upload a UTF-8 CSV file.")
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames or "registration_number" not in [h.strip().lower() for h in reader.fieldnames]:
        raise HTTPException(400, "CSV must contain a registration_number column.")
    key = next(h for h in reader.fieldnames if h.strip().lower() == "registration_number")
    rows, seen, invalid = [], set(), []
    for row in reader:
        reg = (row.get(key) or "").strip()
        if not reg:
            continue
        if not REGISTRATION_PATTERN.fullmatch(reg):
            invalid.append(reg)
            continue
        if reg not in seen:
            seen.add(reg)
            rows.append(reg)
    return rows, invalid

@app.post("/api/results/preview")
async def preview(file: UploadFile = File(...)):
    rows, invalid = await read_csv(file)
    return {"valid_count": len(rows), "invalid_count": len(invalid),
            "registration_numbers": rows[:500], "invalid_examples": invalid[:20],
            "validation_note": "Format validation only; this does not verify student identity, college affiliation, or results."}

@app.post("/api/results/export-csv")
async def export_csv(file: UploadFile = File(...)):
    rows, invalid = await read_csv(file)
    wb = Workbook()
    ws = wb.active
    ws.title = "Registration List"
    ws.append(["Registration Number"])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="17365D")
        cell.alignment = Alignment(horizontal="center")
    for reg in rows:
        ws.append([reg])
    ws.column_dimensions["A"].width = 24
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return StreamingResponse(output, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="beu-registration-list.xlsx"'})
