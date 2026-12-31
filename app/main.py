from io import BytesIO, StringIO
import json, hashlib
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
import psycopg
from psycopg.rows import dict_row

app = FastAPI(title="BEU Result Hub", version="0.5.1")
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

@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard():
    with open("app/static/admin.html", encoding="utf-8") as f:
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


def extract_pdf_result(raw: bytes):
    try:
        reader = PdfReader(BytesIO(raw))
        if reader.is_encrypted:
            raise HTTPException(400, "This PDF is password-protected. Upload an unlocked result PDF.")
        if len(reader.pages) > 8:
            raise HTTPException(422, "This PDF exceeds the supported 8-page result layout. No result was saved.")
        pages = [page.extract_text() or "" for page in reader.pages]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "Could not read this PDF. Please upload the original BEU result PDF.")
    if not pages or any(not page.strip() for page in pages):
        raise HTTPException(422, "One or more pages have no selectable text. Upload the complete original BEU result PDF; OCR support is not enabled.")

    text = "\n".join(pages)
    normalized = re.sub(r"[ \t]+", " ", text)

    def field(pattern):
        match = re.search(pattern, normalized, re.I)
        return match.group(1).strip() if match else ""

    registration = field(r"Registration\s*No\s*:\s*(\d{11})\b")
    student_name = field(r"Student\s*Name\s*:\s*([^\n]+)")
    college_line = field(r"College\s*Name\s*:\s*([^\n]+)")
    course_line = field(r"Course\s*Name\s*:\s*([^\n]+)")
    college = re.sub(r"^\s*\d+\s*-\s*", "", college_line).strip()
    branch = re.sub(r"^\s*\d+\s*-\s*", "", course_line).strip()
    sem_match = re.search(r"Semester\s*:\s*(VIII|VII|VI|IV|V|III|II|I|[1-8])\b", normalized, re.I)
    semester = sem_match.group(1).upper() if sem_match else ""
    roman = {"I":1,"II":2,"III":3,"IV":4,"V":5,"VI":6,"VII":7,"VIII":8}
    semester_number = roman.get(semester, int(semester) if semester.isdigit() else None)

    if not registration or not student_name or not college or not branch or not semester_number:
        raise HTTPException(422, "Could not identify all student details and semester in this BEU PDF. No result was saved.")

    marks = r"(?:\d{1,3}|AB|NA|N/A|NE|CA|UMC|-)"
    grade = r"(?:[A-FOPS][+-]?\*?|AB|NA|N/A|NE|CA|UMC|-)"
    row_tail = re.compile(
        rf"^(.*?)\s+({marks})\s+({marks})\s+({marks})\s+({grade})\s+(\d+(?:\.\d+)?)\s*$", re.I
    )
    code_pattern = re.compile(r"^(\d{6}[A-Z]?)\b(?:\s+(.*))?$", re.I)
    subject_rows = []
    current_code = None
    current_parts = []
    seen_codes = set()
    in_subject_table = False
    reached_summary = False
    section_start_count = None

    def incomplete():
        # Avoid returning extracted student information or partial results.
        raise HTTPException(422, "A subject row could not be extracted completely or consistently. Upload the original complete BEU result PDF. No result was saved.")

    def finish_row():
        nonlocal current_code, current_parts
        joined = " ".join(current_parts).strip()
        match = row_tail.fullmatch(joined)
        if not match:
            return False
        name, ese, ia, total, grd, credit = match.groups()
        if not name.strip() or not re.search(r"[A-Za-z]", name):
            incomplete()
        if all(v.isdigit() for v in (ese, ia, total)) and int(ese) + int(ia) != int(total):
            incomplete()
        if current_code in seen_codes:
            incomplete()
        seen_codes.add(current_code)
        subject_rows.append({
            "code": current_code, "name": name.strip(),
            "external_marks": ese.upper(), "internal_marks": ia.upper(),
            "total_marks": total.upper(), "grade": grd.upper(), "credit": credit
        })
        current_code, current_parts = None, []
        return True

    def is_table_noise(line):
        upper = line.upper()
        return (
            re.sub(r"\s+", "", upper) == "BIHARENGINEERINGUNIVERSITY,PATNA"
            or upper in ("SUBJECT", "CODE", "WEB COPY", "BIHAR ENGINEERING UNIVERSITY,", "BIHAR ENGINEERING UNIVERSITY, PATNA", "PATNA", "ACCESSIBILITY")
            or upper.startswith(("SUBJECT CODE SUBJECT NAME", "CODE SUBJECT NAME", "SUBJECT NAME ESE IA"))
            or re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4},\s+\d{1,2}:\d{2}\s*(?:AM|PM)\s+BEU BIHAR", upper) is not None
            or upper.startswith("HTTPS://BEU-BIH.AC.IN/")
            or re.fullmatch(r"\d+\s*/\s*\d+", line) is not None
            or all(ord(c) >= 0xE000 and ord(c) <= 0xF8FF for c in line)
        )

    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        upper = line.upper()
        if not line:
            continue
        if upper in ("THEORY", "PRACTICAL"):
            if reached_summary or current_code or (section_start_count is not None and len(subject_rows) == section_start_count):
                incomplete()
            in_subject_table = True
            section_start_count = len(subject_rows)
            continue
        if upper.startswith("SGPA") or upper.startswith("REMARKS"):
            if current_code or (in_subject_table and section_start_count == len(subject_rows)):
                incomplete()
            if in_subject_table:
                reached_summary = True
            in_subject_table = False
            continue
        if not in_subject_table:
            continue
        if is_table_noise(line):
            continue
        code_match = code_pattern.fullmatch(line)
        if code_match:
            if current_code:
                incomplete()
            current_code = code_match.group(1).upper()
            current_parts = [code_match.group(2) or ""]
            finish_row()
        elif current_code:
            current_parts.append(line)
            finish_row()
        else:
            # Unrecognized lines in the table may be a dropped or split subject row.
            incomplete()

    if current_code or not subject_rows or not reached_summary:
        incomplete()

    # A complete BEU summary contains eight semester values plus current CGPA.
    # A dash is a legitimate explicitly printed unavailable value, unlike a missing column.
    sgpa_values = {}
    current_cgpa = ""
    for raw_line in text.splitlines():
        match = re.fullmatch(r"\s*SGPA\s+((?:\d+(?:\.\d+)?|-)\s+(?:(?:\d+(?:\.\d+)?|-)\s+){7}(?:\d+(?:\.\d+)?|-))\s*", raw_line, re.I)
        if match:
            vals = match.group(1).split()
            if any(v != "-" and not 0 <= float(v) <= 10 for v in vals):
                raise HTTPException(422, "The SGPA/CGPA summary contains an invalid value. No result was saved.")
            sgpa_values = {str(i+1): vals[i] for i in range(8)}
            current_cgpa = vals[8]
            break
    remarks = field(r"Remarks:\s*([^\n]+)")
    if not sgpa_values or not remarks:
        raise HTTPException(422, "The complete SGPA/CGPA summary or result status could not be extracted. No result was saved.")

    return {
        "registration_number": registration, "student_name": student_name,
        "college": college, "branch": branch, "semester": semester_number,
        "subjects": subject_rows, "sgpa": sgpa_values[str(semester_number)] if sgpa_values[str(semester_number)] != "-" else "",
        "semester_sgpa": sgpa_values, "cgpa": current_cgpa if current_cgpa != "-" else "", "result_status": remarks,
        "extraction_note": "Extracted from the uploaded selectable-text BEU PDF. Verify every subject, mark and summary against the original before confirmation."
    }


@app.post("/api/student/preview")
async def student_result_preview(
    registration_number: str = Form(...),
    consent: str = Form(...),
    consent_version: str = Form(...),
    result_pdf: UploadFile = File(...)
):
    registration_number = registration_number.strip()
    if not REGISTRATION_PATTERN.fullmatch(registration_number):
        raise HTTPException(400, "Enter a valid 11-digit registration number.")
    if consent.lower() not in ("yes", "true", "1"):
        raise HTTPException(400, "Student consent is required before processing this result.")
    if consent_version != "1.0":
        raise HTTPException(400, "Please accept the current consent statement.")
    raw = await read_upload(result_pdf)
    if not (result_pdf.filename or "").lower().endswith(".pdf") or not raw.startswith(b"%PDF"):
        raise HTTPException(400, "Upload a valid BEU result PDF.")
    result = extract_pdf_result(raw)
    if result["registration_number"] != registration_number:
        raise HTTPException(400, "The registration number in the PDF does not match the number entered. Please check and upload the correct result.")
    result.update({
        "status": "preview_ready",
        "storage_status": "not_saved",
        "message": "Result details extracted. Verify the preview; nothing has been stored yet."
    })
    return result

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


def database_connection():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise HTTPException(503, "Persistent database is not configured.")
    try:
        return psycopg.connect(url, row_factory=dict_row, connect_timeout=8)
    except Exception:
        audit.exception("database_connection_failed")
        raise HTTPException(503, "Database is temporarily unavailable.")

@app.post("/api/student/confirm")
async def confirm_student_result(
    registration_number: str = Form(...),
    consent: str = Form(...),
    consent_version: str = Form(...),
    result_pdf: UploadFile = File(...)
):
    registration_number = registration_number.strip()
    if not REGISTRATION_PATTERN.fullmatch(registration_number):
        raise HTTPException(400, "Enter a valid 11-digit registration number.")
    if consent.lower() not in ("yes", "true", "1") or consent_version != "1.0":
        raise HTTPException(400, "Current student consent is required.")
    raw = await read_upload(result_pdf)
    if not (result_pdf.filename or "").lower().endswith(".pdf") or not raw.startswith(b"%PDF"):
        raise HTTPException(400, "Upload a valid BEU result PDF.")
    result = extract_pdf_result(raw)
    if result["registration_number"] != registration_number:
        raise HTTPException(400, "Registration number does not match the uploaded PDF.")
    try:
        semester = int(result["semester"])
    except (ValueError, TypeError):
        raise HTTPException(422, "Semester could not be identified reliably.")
    if not 1 <= semester <= 8:
        raise HTTPException(422, "Semester is outside the supported range.")
    digest = hashlib.sha256(raw).hexdigest()
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO student_results
                    (registration_number, student_name, college, branch, semester, sgpa, cgpa,
                     result_status, consent_given, consent_at, consent_version,
                     student_confirmed_at, source_pdf_sha256)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,TRUE,now(),%s,now(),%s)
                    RETURNING id
                """, (registration_number, result["student_name"], result["college"], result["branch"],
                      semester, result.get("sgpa") or None, result.get("cgpa") or None,
                      result.get("result_status") or None, consent_version, digest))
                result_id = cur.fetchone()["id"]
                for subject in result["subjects"]:
                    cur.execute("""
                        INSERT INTO student_subjects
                        (result_id, subject_code, subject_name, internal_marks, external_marks,
                         total_marks, grade, credits)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    """, (result_id, subject["code"], subject["name"], subject.get("internal_marks"),
                          subject.get("external_marks"), subject.get("total_marks"),
                          subject.get("grade"), subject.get("credit") or None))
        return {"status":"saved", "result_id":result_id,
                "message":"Your confirmed result has been saved. You can request deletion through the site administrator."}
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "A result for this registration number and semester already exists. Contact the administrator if a correction is needed.")
    except HTTPException:
        raise
    except Exception:
        audit.exception("student_result_save_failed")
        raise HTTPException(503, "The result could not be saved. No success was recorded.")

@app.get("/api/admin/results.xlsx")
def admin_results_xlsx(request: Request, x_admin_token: str = Header(default=""),
                       college: str = "", branch: str = "", semester: int = 0):
    require_admin(x_admin_token)
    return admin_results_export("xlsx", college, branch, semester)

@app.get("/api/admin/results.pdf")
def admin_results_pdf(request: Request, x_admin_token: str = Header(default=""),
                      college: str = "", branch: str = "", semester: int = 0):
    require_admin(x_admin_token)
    return admin_results_export("pdf", college, branch, semester)

def admin_results_export(fmt: str, college: str, branch: str, semester: int):
    if semester and not 1 <= semester <= 8:
        raise HTTPException(400, "Semester must be between 1 and 8.")
    clauses, params = [], []
    if college:
        clauses.append("r.college = %s"); params.append(college)
    if branch:
        clauses.append("r.branch = %s"); params.append(branch)
    if semester:
        clauses.append("r.semester = %s"); params.append(semester)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT r.registration_number, r.student_name, r.college, r.branch, r.semester,
                           r.sgpa, r.cgpa, r.result_status, s.subject_code, s.subject_name,
                           s.internal_marks, s.external_marks, s.total_marks, s.grade, s.credits
                    FROM student_results r
                    LEFT JOIN student_subjects s ON s.result_id = r.id
                """ + where + " ORDER BY r.college, r.branch, r.semester, r.registration_number, s.subject_code",
                params)
                rows = [dict(row) for row in cur.fetchall()]
    except HTTPException:
        raise
    except Exception:
        audit.exception("admin_export_failed")
        raise HTTPException(503, "Could not retrieve stored results.")
    if not rows:
        raise HTTPException(404, "No saved results match these filters.")
    columns = ["registration_number","student_name","college","branch","semester","sgpa","cgpa",
               "result_status","subject_code","subject_name","internal_marks","external_marks",
               "total_marks","grade","credits"]
    clean = [{k: ("" if row.get(k) is None else str(row.get(k))) for k in columns} for row in rows]
    if fmt == "xlsx":
        wb = Workbook(); ws = wb.active; ws.title = "BEU Results"; ws.append(columns)
        for row in clean: ws.append([row[k] for k in columns])
        ws.freeze_panes = "A2"; ws.auto_filter.ref = ws.dimensions
        out = BytesIO(); wb.save(out); out.seek(0)
        return StreamingResponse(out, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition":'attachment; filename="beu-results.xlsx"'})
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), rightMargin=12, leftMargin=12)
    data = [columns] + [[row[k] for k in columns] for row in clean]
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#17365D")),
        ("TEXTCOLOR",(0,0),(-1,0),colors.white),("FONTSIZE",(0,0),(-1,-1),5),
        ("GRID",(0,0),(-1,-1),0.3,colors.grey)]))
    doc.build([Paragraph("BEU Result Hub — Saved Results", getSampleStyleSheet()["Title"]), table])
    out.seek(0)
    return StreamingResponse(out, media_type="application/pdf",
        headers={"Content-Disposition":'attachment; filename="beu-results.pdf"'})



@app.get("/api/public/summary")
def public_summary():
    with database_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT college, branch, semester, count(*) AS students,
                CASE WHEN count(sgpa)>=10 THEN round(avg(sgpa),1) END AS sgpa,
                CASE WHEN count(cgpa)>=10 THEN round(avg(cgpa),1) END AS cgpa
                FROM student_results WHERE consent_given IS TRUE
                GROUP BY college,branch,semester HAVING count(*)>=10
                ORDER BY college,branch,semester""")
            return {"groups":cur.fetchall()}

@app.get("/api/public/results.{fmt}")
def public_export(fmt: str):
    cols=["college","branch","semester","students","sgpa","cgpa"]
    data=[[str(r[c]) if r[c] is not None else "" for c in cols] for r in public_summary()["groups"]]
    out=BytesIO()
    if fmt=="xlsx":
        wb=Workbook(); ws=wb.active; ws.append(cols)
        for row in data:
            ws.append(row)
            for cell in ws[ws.max_row]: cell.data_type="s"
        wb.save(out)
        media="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif fmt=="pdf":
        from xml.sax.saxutils import escape
        style=getSampleStyleSheet()["BodyText"]
        table=Table([cols]+[[Paragraph(escape(v),style) for v in row] for row in data],colWidths=[210,210,65,65,65,65],repeatRows=1)
        SimpleDocTemplate(out,pagesize=landscape(A4),leftMargin=30,rightMargin=30).build([Paragraph("BEU public statistics",getSampleStyleSheet()["Title"]),table])
        media="application/pdf"
    else:
        raise HTTPException(404,"Unknown format")
    out.seek(0)
    return StreamingResponse(out,media_type=media,headers={"Content-Disposition":f'attachment; filename="beu-public-statistics.{fmt}"'})
