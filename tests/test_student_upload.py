"""Synthetic BEU-style results; no real student data or database writes."""
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas

from app import main


REG = "24000000001"
HEADER = [
    "BIHAR ENGINEERING UNIVERSITY, PATNA",
    "Semester: VI",
    "Registration",
    "No:",
    REG,
    "Student Name: TEST STUDENT",
    "College Name: TEST COLLEGE",
    "Course Name: TEST BRANCH",
    "THEORY",
    "Subject Code Subject Name ESE IA Total Grade Credit",
]
ROW = "123456 Test Theory 54 27 81 A 3"
PRACTICAL = [
    "PRACTICAL",
    "Subject",
    "Code Subject Name ESE IA Total Grade Credit",
    "123456P Test Practical",
    "Lab",
    "26 17 43 A+ 2",
]
SUMMARY = [
    "SGPA / CGPA",
    "Semester I II III IV V VI VII VIII Cur. CGPA",
    "SGPA 8.49 8.34 8.38 8.37 8.41 8.7 - - 8.45",
    "Remarks: PASS",
]


def make_pdf(pages):
    out = BytesIO()
    pdf = canvas.Canvas(out)
    for lines in pages:
        for i, line in enumerate(lines):
            pdf.drawString(40, 790 - i * 18, line)
        pdf.showPage()
    pdf.save()
    return out.getvalue()


class StudentUploadTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def upload(self, endpoint, raw, consent="yes", registration=REG):
        return self.client.post(
            "/api/student/" + endpoint,
            data={"registration_number": registration, "consent": consent, "consent_version": "1.0"},
            files={"result_pdf": ("synthetic-test.pdf", raw, "application/pdf")},
        )

    def valid_pdf(self):
        return make_pdf([HEADER + [ROW, "B I HA R  E N G I N E E R I N G  U N I V E R S I T Y ,  P A T N A", "WEB COPY"], PRACTICAL + SUMMARY])

    def test_real_entrypoint_and_complete_preview(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/api/health").json()["version"], "0.5.1")
        with patch.object(main, "database_connection") as db:
            response = self.upload("preview", self.valid_pdf())
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(result["storage_status"], "not_saved")
            self.assertEqual([r["code"] for r in result["subjects"]], ["123456", "123456P"])
            self.assertEqual(result["sgpa"], "8.7")
            self.assertEqual(result["cgpa"], "8.45")
            db.assert_not_called()

    def test_numeric_semester_is_normalized_in_preview_and_confirm(self):
        header = [line.replace("Semester: VI", "Semester: 6") for line in HEADER]
        raw = make_pdf([header + [ROW] + SUMMARY])
        response = self.upload("preview", raw)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["semester"], 6)
        with patch.object(main, "database_connection") as db:
            cursor = MagicMock()
            db.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
            cursor.fetchone.return_value = {"id": 456}
            response = self.upload("confirm", raw)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(cursor.execute.call_args_list[0].args[1][4], 6)

    def test_confirm_writes_every_subject_after_consent(self):
        with patch.object(main, "database_connection") as db:
            cursor = MagicMock()
            db.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
            cursor.fetchone.return_value = {"id": 123}
            response = self.upload("confirm", self.valid_pdf())
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "saved")
            self.assertEqual(cursor.execute.call_count, 3)
            self.assertEqual([call.args[1][1] for call in cursor.execute.call_args_list[1:]], ["123456", "123456P"])

    def test_malformed_rows_and_summaries_never_reach_database(self):
        cases = [
            [HEADER + [ROW, "123457 Missing marks"] + SUMMARY],
            [HEADER + [ROW, "123457 Incorrect sum 50 25 90 A 3"] + SUMMARY],
            [HEADER + [ROW, ROW] + SUMMARY],
            [HEADER + [ROW, "Malformed 12345 Lost subject 40 20 60 B 3"] + SUMMARY],
            [HEADER + [ROW] + SUMMARY[:2]],
            [HEADER + [ROW] + SUMMARY[:-1]],
            [HEADER + [ROW, "PRACTICAL"] + SUMMARY],
            [HEADER + [ROW], []],
        ]
        with patch.object(main, "database_connection") as db:
            for pages in cases:
                for endpoint in ("preview", "confirm"):
                    with self.subTest(pages=pages, endpoint=endpoint):
                        response = self.upload(endpoint, make_pdf(pages))
                        self.assertEqual(response.status_code, 422, response.text)
            db.assert_not_called()

    def test_consent_and_registration_required(self):
        with patch.object(main, "database_connection") as db:
            for endpoint in ("preview", "confirm"):
                self.assertEqual(self.upload(endpoint, self.valid_pdf(), consent="no").status_code, 400)
                self.assertEqual(self.upload(endpoint, self.valid_pdf(), registration="24000000002").status_code, 400)
            db.assert_not_called()


if __name__ == "__main__":
    unittest.main()
