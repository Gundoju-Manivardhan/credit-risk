"""Defensive security tests for CORS, endpoint authorization, and input validation."""
import base64
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from features import FEATURE_COLUMNS
from main import app
import model

VALID_RAW = {
    "LIMIT_BAL": 50000.0, "SEX": 2, "EDUCATION": 2, "MARRIAGE": 1, "AGE": 30,
    "PAY_0": 0, "PAY_2": 0, "PAY_3": 0, "PAY_4": 0, "PAY_5": 0, "PAY_6": 0,
    "BILL_AMT1": 5000.0, "BILL_AMT2": 5000.0, "BILL_AMT3": 5000.0,
    "BILL_AMT4": 5000.0, "BILL_AMT5": 5000.0, "BILL_AMT6": 5000.0,
    "PAY_AMT1": 1000.0, "PAY_AMT2": 1000.0, "PAY_AMT3": 1000.0,
    "PAY_AMT4": 1000.0, "PAY_AMT5": 1000.0, "PAY_AMT6": 1000.0,
}


class TestSecurityAndValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        model.load_artifacts()
        cls.client = TestClient(app)

    def setUp(self):
        self.env_patcher = patch.dict(os.environ, {"EMPLOYEE_API_KEY": "sec-test-key-123"})
        self.env_patcher.start()
        self.auth = {"X-Employee-Key": "sec-test-key-123"}

    def tearDown(self):
        self.env_patcher.stop()

    def test_01_cors_blocks_untrusted_origin(self):
        res = self.client.get("/api/health", headers={"Origin": "https://evil.example.com"})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("access-control-allow-origin", res.headers)

        res_ok = self.client.get("/api/health", headers={"Origin": "http://127.0.0.1:3000"})
        self.assertEqual(res_ok.headers.get("access-control-allow-origin"), "http://127.0.0.1:3000")
        self.assertNotEqual(res_ok.headers.get("access-control-allow-credentials"), "true")

    def test_02_unauthorized_access_rejected(self):
        protected_posts = [
            ("/api/predict", VALID_RAW),
            ("/api/predict/batch", {"records": [VALID_RAW]}),
            ("/api/ntc/ocr", {"files": [{"filename": "a.txt", "content_base64": "aGVsbG8="}]}),
            ("/api/ntc/assess", {"monthly_income": 40000}),
        ]
        for path, body in protected_posts:
            self.assertEqual(self.client.post(path, json=body).status_code, 401, path)
            self.assertEqual(
                self.client.post(path, json=body, headers={"X-Employee-Key": "wrong-key"}).status_code,
                401,
                path,
            )

        for path in ("/api/demo-applicants", "/api/email/logs"):
            self.assertEqual(self.client.get(path).status_code, 401, path)
            self.assertEqual(self.client.get(path, headers={"X-Employee-Key": "wrong"}).status_code, 401, path)

    def test_03_input_validation_raw_and_full_43(self):
        # Zero & negative LIMIT_BAL
        for bad_lim in (0, -5000):
            bad = dict(VALID_RAW, LIMIT_BAL=bad_lim)
            self.assertEqual(self.client.post("/api/predict", json=bad, headers=self.auth).status_code, 400)
            self.assertEqual(self.client.post("/api/predict/raw", json=bad, headers=self.auth).status_code, 422)

        # Negative payment, invalid age, invalid categorical SEX, invalid PAY_0
        for patch_fields in (
            {"PAY_AMT1": -100},
            {"AGE": 15},
            {"AGE": 120},
            {"SEX": 9},
            {"EDUCATION": 9},
            {"MARRIAGE": 9},
            {"PAY_0": 15},
        ):
            bad = dict(VALID_RAW, **patch_fields)
            self.assertEqual(self.client.post("/api/predict", json=bad, headers=self.auth).status_code, 400, patch_fields)

        # Missing value
        incomplete = dict(VALID_RAW)
        incomplete.pop("LIMIT_BAL")
        self.assertEqual(self.client.post("/api/predict", json=incomplete, headers=self.auth).status_code, 400)

        # Full 43-feature path must NOT bypass raw bounds
        full_43 = {col: 0.0 for col in FEATURE_COLUMNS}
        full_43.update(VALID_RAW)
        full_43["LIMIT_BAL"] = 0.0
        self.assertEqual(self.client.post("/api/predict", json=full_43, headers=self.auth).status_code, 400)

        # Threshold bounds
        for bad_t in (-0.1, 1.5):
            payload = dict(VALID_RAW, threshold=bad_t)
            self.assertEqual(self.client.post("/api/predict", json=payload, headers=self.auth).status_code, 422)

    def test_04_ocr_input_abuse_rejected_cleanly(self):
        # Invalid base64 -> 400 (never 500)
        res_b64 = self.client.post(
            "/api/ntc/ocr",
            json={"files": [{"filename": "bad.txt", "content_base64": "!!!not-base64!!!"}]},
            headers=self.auth,
        )
        self.assertEqual(res_b64.status_code, 400)

        # Corrupted PNG -> 400
        res_img = self.client.post(
            "/api/ntc/ocr",
            json={"files": [{"filename": "bad.png", "content_base64": base64.b64encode(b"not-a-png").decode()}]},
            headers=self.auth,
        )
        self.assertEqual(res_img.status_code, 400)

        # Unsupported extension -> 400
        res_ext = self.client.post(
            "/api/ntc/ocr",
            json={"files": [{"filename": "script.exe", "content_base64": base64.b64encode(b"MZ").decode()}]},
            headers=self.auth,
        )
        self.assertEqual(res_ext.status_code, 400)
