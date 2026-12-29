from io import BytesIO, StringIO
import csv
import hmac
import os
import re
import time
import logging
from collections import defaultdict, deque
from fastapi import Request

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet

app = FastAPI(title="BEU Result Hub", version="0.3.0")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
logging.basicConfig(level=logging.INFO)
audit = logging.getLogger("beu_result_hub.audit")
_request_times = defaultdict(deque)

def enforce_rate_limit(request: Request, limit=12, window=60):
    now = time.monotonic()
    key = request.client.host if request.client else "unknown"
    events = _request_times[key]
    while events and now - events[0] > window:
        events.popleft()
    if len(events) >= limit:
        audit.warning("rate_limit_rejected ip=%s path=%s", key, request.url.path)
        raise HTTPException(429, "Too many requests. Please wait one minute.")
    events.append(now)

def audit_upload(request: Request, action: str, count: int, skipped: int):
    client = request.client.host if request.client else "unknown"
    audit.info("upload_processed action=%s ip=%s rows=%d invalid_rows=%d", action, client, count, skipped)


REGISTRATION_PATTERN = re.compile(r"^\d{11}$")
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
RESULT_COLUMNS = ["registration_number", "student_name", "branch", "subject_code",
                  "subject_name", "internal_marks", "external_marks", "total_marks",
                  "grade", "result_status"]

@app.get("/", response_class=HTMLResponse)
def home():
    with open("app/static/index.html", encoding="utf-8") as f:
        return f.read()

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "BEU Result Hub", "version": app.version}

@app.get("/api/config")
def config():
    return {
        "college": "Saharsa College of Engineering",
        "college_code": "132",\n        "registration_pattern": "241531320XX (working pattern supplied for SCE 2024 batch, CSE-DS)",
        "college_code_source": "BEU examination-centre listing",
        "batch": "2024-2028",
        "semesters": list(range(1, 9)),
        "source_status": "official_portal_manual_only",\n        "registration_validation": "SCE 2024 CSE-DS pattern only; confirm each registration number against official records",
        "result_source": "https://beu-bih.ac.in/result-one",
        "notice": "No public bulk API or authorized bulk connector has been established. Upload only result files you are authorized to process."
    }

def require_admin(token):
    expected = os.getenv("ADMIN_API_KEY", "")
    if not expected:
        raise HTTPException(503, "Admin uploads are disabled until ADMIN_API_KEY is configured in Render.")
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(401, "Invalid admin token.")

async def file_bytes(file):
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds 10 MB.")
    return raw

async def read_registration_csv(file):
    raw = await file_bytes(file)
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
        elif reg not in seen:
            seen.add(reg)
            rows.append(reg)
    return rows, invalid

async def read_result_rows(file):
    raw = await file_bytes(file)
    name = (file.filename or "").lower()
    try:
        if name.endswith(".csv"):
            data = list(csv.DictReader(StringIO(raw.decode("utf-8-sig"))))
        elif name.endswith(".xlsx"):
            wb = load_workbook(BytesIO(raw), read_only=True, data_only=True)
            ws = wb.active
            iterator = ws.iter_rows(values_only=True)
            headers = [str(v or "").strip().lower() for v in next(iterator, [])]
            data = [dict(zip(headers, row)) for row in iterator]
        else:
            raise HTTPException(400, "Result files must be .csv or .xlsx.")
    except (UnicodeDecodeError, ValueError, StopIteration):
        raise HTTPException(400, "Could not read the file. Use a valid UTF-8 CSV or XLSX.")
    if not data:
        raise HTTPException(400, "The uploaded result file is empty.")
    headers = set(data[0].keys())
    missing = [c for c in RESULT_COLUMNS if c not in headers]
    if missing:
        raise HTTPException(400, "Missing required columns: " + ", ".join(missing))
    output, invalid = [], 0
    for row in data:
        item = {c: str(row.get(c) if row.get(c) is not None else "").strip() for c in RESULT_COLUMNS}
        if not REGISTRATION_PATTERN.fullmatch(item["registration_number"]):
            invalid += 1
            continue
        output.append(item)
    if not output:
        raise HTTPException(400, "No rows with valid 11-digit registration numbers were found.")
    return output, invalid

def xlsx_bytes(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "College Results"
    ws.append(RESULT_COLUMNS)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="17365D")
        cell.alignment = Alignment(horizontal="center")
    for row in rows:
        ws.append([row.get(c, "") for c in RESULT_COLUMNS])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for col, width in zip("ABCDEFGHIJ", [22, 24, 20, 16, 30, 16, 16, 14, 12, 16]):
        ws.column_dimensions[col].width = width
    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out

def pdf_bytes(rows):
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), rightMargin=18, leftMargin=18, topMargin=22, bottomMargin=22)
    styles = getSampleStyleSheet()
    elements = [Paragraph("BEU Result Hub — Uploaded College Result Data", styles["Title"]),
                Paragraph("Unofficial report generated from an authorized uploaded file. Verify against the university-issued result.", styles["BodyText"]),
                Spacer(1, 12)]
    data = [[c.replace("_", " ").title() for c in RESULT_COLUMNS]]
    data += [[r.get(c, "") for c in RESULT_COLUMNS] for r in rows]
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#17365D")),
        ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,-1), 6),
        ("GRID", (0,0), (-1,-1), 0.35, colors.HexColor("#CBD5E1")),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F1F5F9")]),
        ("TOPPADDING", (0,0), (-1,-1), 5), ("BOTTOMPADDING", (0,0), (-1,-1), 5)
    ]))
    elements.append(table)
    doc.build(elements)
    out.seek(0)
    return out

@app.post("/api/results/preview")
async def preview(file: UploadFile = File(...)):
    rows, invalid = await read_registration_csv(file)
    return {"valid_count": len(rows), "invalid_count": len(invalid),
            "registration_numbers": rows[:500], "invalid_examples": invalid[:20],
            "validation_note": "Format validation only; it does not verify student identity, college affiliation, or results."}

@app.post("/api/results/export-csv")
async def export_registration_xlsx(file: UploadFile = File(...)):
    rows, _ = await read_registration_csv(file)
    wb = Workbook()
    ws = wb.active
    ws.title = "Registration List"
    ws.append(["Registration Number"])
    for reg in rows:
        ws.append([reg])
    ws.column_dimensions["A"].width = 24
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return StreamingResponse(output, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="beu-registration-list.xlsx"'})

@app.post("/api/results/result-preview")
async def result_preview(file: UploadFile = File(...), x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    rows, invalid = await read_result_rows(file)
    return {"row_count": len(rows), "invalid_rows_skipped": invalid,
            "columns": RESULT_COLUMNS, "sample": rows[:10],
            "note": "Uploaded data only; not independently verified by BEU."}

@app.post("/api/results/export-results.xlsx")
async def export_results_xlsx(file: UploadFile = File(...), x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    rows, _ = await read_result_rows(file)
    output = xlsx_bytes(rows)
    return StreamingResponse(output, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="beu-college-results.xlsx"'})

@app.post("/api/results/export-results.pdf")
async def export_results_pdf(file: UploadFile = File(...), x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    rows, _ = await read_result_rows(file)
    output = pdf_bytes(rows)
    return StreamingResponse(output, media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="beu-college-results.pdf"'})
