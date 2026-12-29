# BEU Result Hub

An independent early-stage website for organizing authorized Bihar Engineering University (BEU) college result data. This is **not** an official BEU service.

## Current MVP
- FastAPI website served from the same service.
- SCE workspace configuration (college code 132 is provisional and must be verified).
- CSV upload preview and 11-digit registration-number format check.
- Excel export of the uploaded registration-number list.
- No BEU scraping, no live result connector, and no bypass of CAPTCHA, login, or access controls.

## Run locally
```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000

## CSV format
A UTF-8 CSV file with a header named `registration_number` and one registration number per row. Validation checks only the 11-digit shape; it does not establish that a registration number exists, belongs to SCE, or has a particular result.

## Deploy on Render
The included `render.yaml` defines a Python web service. Connect this repository in Render and deploy the Blueprint.

## Before production
- Confirm college code and registration-number rules from authoritative BEU documentation.
- Establish permission and a compliant data source before adding any result retrieval.
- Add authentication, rate limits, audit logging, privacy controls, and secure storage before handling student data.
- Do not upload student personal data unless authorized.
