# BEU Result Hub

An independent early-stage website for organizing authorized Bihar Engineering University (BEU) college result data. This is **not** an official BEU service.

## Current MVP
- FastAPI website with a university-wide selector for 38 government engineering colleges.
- CSV registration-list preview and Excel export.
- Official BEU result-page handoff; students complete any CAPTCHA themselves.
- Admin-protected result-file preview and Excel/PDF report generation.
- Mandatory consent fields on every result row: `consent_given`, `consent_timestamp`, and `consent_version`.
- Admin must also confirm that each student separately and voluntarily consented before processing.
- No persistent result database and no authorized BEU result connector are configured yet.

## Result-file consent requirements
Every result CSV/XLSX must contain these fields in addition to the result fields:
`registration_number, student_name, branch, subject_code, subject_name, internal_marks, external_marks, total_marks, grade, result_status, consent_given, consent_timestamp, consent_version`.

For each student row:
- `consent_given` must be `YES`.
- `consent_timestamp` must contain the date/time consent was obtained (ISO 8601 recommended).
- `consent_version` must be `1.0`.
- Keep an auditable record of the actual consent statement and the student's affirmative action outside this upload file. The fields are evidence metadata, not independent proof of consent.

Do not collect or process a student's result unless the student has clearly and voluntarily agreed. Provide a way to withdraw consent and request deletion before production launch; that workflow is not implemented yet.

## Important technical limitations
- Opening BEU in another tab does not allow this website to read the BEU result page. A permitted BEU API/integration or student-mediated result-file import is needed for result capture.
- No CAPTCHA, login, or access-control bypass is performed.
- Registration validation checks only the 11-digit shape; it does not verify that BEU issued a number.
- The current result-file endpoints generate reports from uploaded files; they do not persist records in a database.
- SGPA/CGPA calculation is not implemented. It must use verified official BEU credit and grading rules.

## Run locally
```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000

## Deploy on Render
The included `render.yaml` defines a Python web service. Connect this repository in Render and deploy the Blueprint.

## Before production
- Obtain written permission or an approved interface for any automated result retrieval.
- Add persistent database storage, student authentication/consent receipts, withdrawal/deletion workflow, retention policy, and role-based admin access.
- Verify college codes and official BEU grading/credit rules.
- Configure `ADMIN_API_KEY` securely in Render.
