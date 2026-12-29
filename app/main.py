from io import BytesIO, StringIO
import json
import csv, hmac, logging, os, re, time
from collections import defaultdict, deque
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from pypdf import PdfReader

app = FastAPI(title="BEU Result Hub", version="0.5.0")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
logging.basicConfig(level=logging.INFO)
audit = logging.getLogger("beu_result_hub.audit")
_request_times = defaultdict(deque)

# General B.Tech registration-number shape: 11 digits (YYBBBCCCXXX).
# This checks format only; it does not verify admission, college, or result.
REGISTRATION_PATTERN = re.compile(r"^\d{11}$")
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
RESULT_COLUMNS = ["registration_number", "student_name", "branch", "subject_code",
                  "subject_name", "internal_marks", "external_marks", "total_marks",
                  "grade", "result_status", "consent_given", "consent_timestamp", "consent_version"]

def enforce_rate_limit(request: Request, limit=12, window=60):
    now = time.monotonic()
    client = request.client.host if request.client else "unknown"
    events = _request_times[client]
    while events and now - events[0] > window:
        events.popleft()
    if len(events) >= limit:
        audit.warning("rate_limit_rejected ip=%s path=%s", client, request.url.path)
        raise HTTPException(429, "Too many requests. Please wait one minute.")
    events.append(now)

def audit_upload(request: Request, action: str, count: int, invalid: int):
    client = request.client.host if request.client else "unknown"
    audit.info("upload_processed action=%s ip=%s rows=%d invalid_rows=%d",
               action, client, count, invalid)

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
        "scope": "BEU university-wide workspace",
        "college_count": 38,
        "college_list_source": "https://beu-bih.ac.in/Affiliation",
        "colleges": ["Shri Phanishwar Nath Renu Engineering College, Araria","Government Engineering College, Arwal","Government Engineering College, Aurangabad","Government Engineering College, Banka","Rashtrakavi Ramdhari Singh Dinkar College of Engineering, Begusarai","Bhagalpur College of Engineering, Bhagalpur","Government Engineering College, Bhojpur","Government Engineering College, Buxar","Darbhanga College of Engineering, Darbhanga","Motihari College of Engineering, Motihari","Gaya College of Engineering, Gaya","Government Engineering College, Gopalganj","Government Engineering College, Jamui","Government Engineering College, Jehanabad","Government Engineering College, Kaimur","Katihar Engineering College, Katihar","Government Engineering College, Khagaria","Government Engineering College, Kishanganj","Government Engineering College, Lakhisarai","B. P. Mandal College of Engineering, Madhepura","Government Engineering College, Madhubani","Government Engineering College, Munger","Muzaffarpur Institute of Technology, Muzaffarpur","Nalanda College of Engineering, Chandi","Government Engineering College, Nawada","Bakhtiyarpur College of Engineering, Patna","Purnea College of Engineering, Purnea","Sershah Engineering College, Sasaram","Saharsa College of Engineering, Saharsa","Government Engineering College, Samastipur","Lok Nayak Jai Prakash Institute of Technology, Chapra","Government Engineering College, Sheikhpura","Government Engineering College, Sheohar","Sitamarhi Institute of Technology, Sitamarhi","Government Engineering College, Siwan","Supaul College of Engineering, Supaul","Government Engineering College, Vaishali","Government Engineering College, West Champaran"],
        "college_codes_status": "Not hardcoded; confirm each code against an authoritative BEU source before using it for filtering.",
        "batch": "Selectable by user",
        "branch": "Selectable by user",
        "registration_pattern": "YYBBBCCCXXX (11 digits)",
        "registration_validation": "11-digit shape check only; does not verify an issued registration number, college, or student.",
        "semesters": list(range(1, 9)),
        "source_status": "manual_authorized_upload_only",
        "result_source": "https://beu-bih.ac.in/result-one",
        "notice": "No authorized public bulk API/connector has been established. Upload only result files you are authorized to process."
    }

def require_admin(token):
    expected = os.getenv("ADMIN_API_KEY", "")
    if not expected:
        raise HTTPException(503, "Admin uploads disabled: site owner must configure ADMIN_API_KEY in Render.")
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(401, "Invalid admin token.")

async def read_upload(file):
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds 10 MB.")
    return raw

async def read_registration_csv(file):
    raw = await read_upload(file)
    try:
        reader = csv.DictReader(StringIO(raw.decode("utf-8-sig")))
    except UnicodeDecodeError:
        raise HTTPException(400, "Please upload a UTF-8 CSV file.")
    if not reader.fieldnames:
        raise HTTPException(400, "CSV file has no header row.")
    key = next((h for h in reader.fieldnames if h and h.strip().lower() == "registration_number"), None)
    if not key:
        raise HTTPException(400, "CSV must contain a registration_number column.")
    rows, invalid, seen = [], [], set()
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
    raw = await read_upload(file)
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
        raise HTTPException(400, "Could not read file. Use valid UTF-8 CSV or XLSX.")
    if not data:
        raise HTTPException(400, "Uploaded result file is empty.")
    missing = [c for c in RESULT_COLUMNS if c not in set(data[0].keys())]
    if missing:
        raise HTTPException(400, "Missing required columns: " + ", ".join(missing))
    output, invalid = [], 0
    for row in data:
        item = {c: str(row.get(c) if row.get(c) is not None else "").strip() for c in RESULT_COLUMNS}
        if item["consent_given"].strip().lower() not in ("yes", "true", "1"):
            raise HTTPException(400, "Consent required: every student row must have consent_given=YES.")
        if not item["consent_timestamp"] or not item["consent_version"]:
            raise HTTPException(400, "Each consented row must include consent_timestamp and consent_version.")
        if not REGISTRATION_PATTERN.fullmatch(item["registration_number"]):
            invalid += 1
            continue
        output.append(item)
    if not output:
        raise HTTPException(400, "No rows matching the configured registration format were found.")
    return output, invalid

def workbook_bytes(rows):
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
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output

def pdf_bytes(rows):
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=landscape(A4),
                            rightMargin=18, leftMargin=18, topMargin=22, bottomMargin=22)
    styles = getSampleStyleSheet()
    elements = [Paragraph("BEU Result Hub — Uploaded College Result Data", styles["Title"]),
                Paragraph("Unofficial report from an authorized upload. Verify against the university-issued result.",
                          styles["BodyText"]), Spacer(1, 12)]
    data = [[c.replace("_", " ").title() for c in RESULT_COLUMNS]]
    data.extend([[row.get(c, "") for c in RESULT_COLUMNS] for row in rows])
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
    output.seek(0)
    return output


def extract_pdf_identity(raw: bytes):
    try:
        reader = PdfReader(BytesIO(raw))
        if reader.is_encrypted:
            raise HTTPException(400, "This PDF is password-protected. Upload an unlocked result PDF.")
        text = "\\n".join(page.extract_text() or "" for page in reader.pages[:8])
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "Could not read this PDF. Please upload the original BEU result PDF.")
    if not text.strip():
        raise HTTPException(422, "No selectable text was found. This may be a scanned PDF; OCR support is not enabled yet.")
    normalized = re.sub(r"[ \\t]+", " ", text)
    name = ""
    patterns = [
        r"(?:Student\\s*Name|Name of Student|Candidate Name)\\s*[:.-]\\s*([A-Z][A-Z .'-]{2,})",
        r"(?:Name)\\s*[:.-]\\s*([A-Z][A-Z .'-]{2,})"
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized, re.I)
        if match:
            name = re.split(r"\\s{2,}|Father|Mother|Registration|Roll|Course|Branch", match.group(1), maxsplit=1, flags=re.I)[0].strip(" :-")
            if name:
                break
    semester_match = re.search(r"(?:(\\d{1,2})(?:st|nd|rd|th)?\\s*Semester|Semester\\s*[:.-]?\\s*(\\d{1,2}))", normalized, re.I)
    semester = next((g for g in semester_match.groups() if g), "") if semester_match else ""
    return {"student_name": name, "semester": semester, "text_detected": True,
            "extraction_note": "Please verify extracted name and semester against the uploaded BEU PDF. Extraction depends on the PDF layout."}

@app.post("/api/student/preview")
async def student_result_preview(
    registration_number: str = Form(...),
    college: str = Form(...),
    branch: str = Form(...),
    sgpa: str = Form(...),
    subjects: str = Form(...),
    consent: str = Form(...),
    consent_version: str = Form(...),
    result_pdf: UploadFile = File(...)
):
    if not REGISTRATION_PATTERN.fullmatch(registration_number.strip()):
        raise HTTPException(400, "Enter a valid 11-digit registration number.")
    if consent.lower() not in ("yes", "true", "1"):
        raise HTTPException(400, "Student consent is required before processing this result.")
    if consent_version != "1.0":
        raise HTTPException(400, "Please accept the current consent statement.")
    if not college.strip() or not branch.strip():
        raise HTTPException(400, "Enter your college and branch.")
    try:
        sgpa_value = float(sgpa)
        if not 0 <= sgpa_value <= 10:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Enter a valid SGPA between 0 and 10.")
    raw = await read_upload(result_pdf)
    if not (result_pdf.filename or "").lower().endswith(".pdf") or not raw.startswith(b"%PDF"):
        raise HTTPException(400, "Upload a valid BEU result PDF.")
    identity = extract_pdf_identity(raw)
    try:
        subject_rows = json.loads(subjects)
        if not isinstance(subject_rows, list) or not subject_rows:
            raise ValueError()
        for subject in subject_rows:
            if not all(str(subject.get(k, "")).strip() for k in ("code", "name", "total", "grade")):
                raise ValueError()
    except (ValueError, TypeError, json.JSONDecodeError, AttributeError):
        raise HTTPException(400, "Enter subjects as valid subject rows with code, name, total and grade.")
    # Preview only: do not persist student data until durable database storage is configured.
    return {"status": "preview_ready", "student_name": identity["student_name"],
            "semester": identity["semester"], "registration_number": registration_number.strip(),
            "college": college.strip(), "branch": branch.strip(), "sgpa": sgpa_value,
            "subjects": subject_rows, "extraction_note": identity["extraction_note"],
            "storage_status": "not_saved",
            "message": "Review the extracted details. Nothing has been stored yet."}

@app.post("/api/student/result")
async def student_result_request(payload: dict):
    registration_number = str(payload.get("registration_number", "")).strip()
    consent = payload.get("consent") is True
    consent_version = str(payload.get("consent_version", "")).strip()
    if not REGISTRATION_PATTERN.fullmatch(registration_number):
        raise HTTPException(400, "Enter a valid 11-digit registration number.")
    if not consent:
        raise HTTPException(400, "Student consent is required.")
    if consent_version != "1.0":
        raise HTTPException(400, "Please accept the current consent statement.")
    # No approved BEU result API or integration is configured yet.
    # Do not store registration numbers or claim a result has been retrieved.
    raise HTTPException(
        501,
        "Automatic BEU result retrieval is not connected yet. Your registration number and consent were not stored. Result retrieval and automatic Excel/PDF generation will be enabled after an approved BEU connection or student-mediated result import is implemented."
    )

@app.post("/api/results/preview")
async def preview(file: UploadFile = File(...)):
    rows, invalid = await read_registration_csv(file)
    return {"valid_count": len(rows), "invalid_count": len(invalid),
            "registration_numbers": rows[:500], "invalid_examples": invalid[:20],
            "validation_note": "Shape check only; no student, college, or result verification."}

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
    return StreamingResponse(output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="beu-registration-list.xlsx"'})

@app.post("/api/results/result-preview")
async def result_preview(request: Request, file: UploadFile = File(...),
                         x_admin_token: str = Header(default="")):
    enforce_rate_limit(request)
    require_admin(x_admin_token)
    rows, invalid = await read_result_rows(file)
    audit_upload(request, "preview", len(rows), invalid)
    return {"row_count": len(rows), "invalid_rows_skipped": invalid,
            "columns": RESULT_COLUMNS, "sample": rows[:10],
            "note": "Uploaded data only; not independently verified by BEU.",
            "consent_check": "Every included row passed the consent fields check."}

@app.post("/api/results/export-results.xlsx")
async def export_results_xlsx(request: Request, file: UploadFile = File(...),
                              x_admin_token: str = Header(default="")):
    enforce_rate_limit(request)
    require_admin(x_admin_token)
    rows, invalid = await read_result_rows(file)
    audit_upload(request, "export_xlsx", len(rows), invalid)
    return StreamingResponse(workbook_bytes(rows),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="beu-college-results.xlsx"'})

@app.post("/api/results/export-results.pdf")
async def export_results_pdf(request: Request, file: UploadFile = File(...),
                             x_admin_token: str = Header(default="")):
    enforce_rate_limit(request)
    require_admin(x_admin_token)
    rows, invalid = await read_result_rows(file)
    audit_upload(request, "export_pdf", len(rows), invalid)
    return StreamingResponse(pdf_bytes(rows), media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="beu-college-results.pdf"'})
