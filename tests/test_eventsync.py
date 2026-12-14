"""Comprehensive automated test suite for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import unittest
from pathlib import Path

from app import create_app
from config import TestConfig
from db import open_connection
from seed import seed_database
from services import process_checkin


class EventSyncTestCase(unittest.TestCase):
    """End-to-end functional, security, concurrency, and reconciliation tests."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp_dir.name) / "test_eventsync.db")

        class IsolatedTestConfig(TestConfig):
            DATABASE_PATH = self.db_path

        self.app = create_app(IsolatedTestConfig, auto_seed=False)
        seed_database(self.db_path, reset=True)
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _extract_csrf(self, html_bytes: bytes) -> str:
        html = html_bytes.decode("utf-8", errors="ignore")
        match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
        if not match:
            match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(match, "CSRF token should be present in page HTML")
        return match.group(1)

    def _login(self, client, username: str, password: str) -> str:
        resp = client.get("/login")
        csrf = self._extract_csrf(resp.data)
        login_resp = client.post(
            "/login",
            data={"csrf_token": csrf, "username": username, "password": password},
            follow_redirects=True,
        )
        self.assertEqual(login_resp.status_code, 200)
        return self._extract_csrf(login_resp.data)

    def _get_session_id(self, session_code: str) -> int:
        conn = open_connection(self.db_path)
        try:
            row = conn.execute("SELECT id FROM sessions WHERE session_code = ?", (session_code,)).fetchone()
            self.assertIsNotNone(row)
            return int(row["id"])
        finally:
            conn.close()

    def test_01_valid_checkin_and_reconciliation(self) -> None:
        csrf = self._login(self.client, "checker_kiosk1", "Checker@EventSync2026")
        ses_id = self._get_session_id("SES-001")

        res = self.client.post(
            "/api/checkin",
            json={
                "session_id": ses_id,
                "code_or_token": "TKN-LIVE01",
                "kiosk_label": "Kiosk-Alpha",
                "idempotency_key": "valid-check-001",
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res.status_code, 201)
        data = res.get_json()
        self.assertEqual(data["status"], "ACCEPTED")
        self.assertEqual(data["checked_in_count"], 2)

        summary = self.client.get("/api/live/summary").get_json()
        self.assertTrue(summary["totals"]["reconciled"])
        self.assertEqual(summary["totals"]["total_checked_in"], summary["totals"]["stored_unique_checkins"])

    def test_02_expired_code_rejected_20s_ago(self) -> None:
        csrf = self._login(self.client, "checker_kiosk1", "Checker@EventSync2026")
        ses_id = self._get_session_id("SES-001")

        res = self.client.post(
            "/api/checkin",
            json={
                "session_id": ses_id,
                "code_or_token": "TKN-EXP20S",
                "idempotency_key": "expired-check-001",
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res.status_code, 410)
        payload = res.get_json()
        self.assertEqual(payload["code"], "EXPIRED_CODE")
        self.assertIn("expired", payload["error"].lower())

    def test_03_double_scan_prevented_and_idempotent_replay_safe(self) -> None:
        csrf = self._login(self.client, "checker_kiosk1", "Checker@EventSync2026")
        ses_id = self._get_session_id("SES-001")

        # First scan succeeds
        first = self.client.post(
            "/api/checkin",
            json={
                "session_id": ses_id,
                "code_or_token": "TKN-LIVE01",
                "idempotency_key": "idem-same-key",
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(first.status_code, 201)

        # Retry with SAME idempotency_key -> safe replay, no double count
        replay = self.client.post(
            "/api/checkin",
            json={
                "session_id": ses_id,
                "code_or_token": "TKN-LIVE01",
                "idempotency_key": "idem-same-key",
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(replay.status_code, 201)
        self.assertTrue(replay.get_json()["idempotent_replay"])

        # Double scan with NEW idempotency_key -> rejected 409
        double_scan = self.client.post(
            "/api/checkin",
            json={
                "session_id": ses_id,
                "code_or_token": "TKN-LIVE01",
                "idempotency_key": "idem-new-key-second-scan",
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(double_scan.status_code, 409)
        self.assertEqual(double_scan.get_json()["code"], "DUPLICATE_CHECKIN")

        summary = self.client.get("/api/live/summary").get_json()
        ses1 = next(s for s in summary["sessions"] if s["session_code"] == "SES-001")
        self.assertEqual(ses1["checked_in_count"], 2)  # 1 seeded + 1 new = 2

    def test_04_invalid_closed_session_and_revoked_code(self) -> None:
        csrf = self._login(self.client, "checker_kiosk1", "Checker@EventSync2026")
        ses1_id = self._get_session_id("SES-001")
        ses4_closed_id = self._get_session_id("SES-004")

        # Revoked code
        rev = self.client.post(
            "/api/checkin",
            json={"session_id": ses1_id, "code_or_token": "TKN-REVOKED", "idempotency_key": "rev-1"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(rev.status_code, 403)
        self.assertEqual(rev.get_json()["code"], "REVOKED_CODE")

        # Closed session
        closed = self.client.post(
            "/api/checkin",
            json={"session_id": ses4_closed_id, "code_or_token": "TKN-LIVE01", "idempotency_key": "closed-1"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(closed.status_code, 400)
        self.assertEqual(closed.get_json()["code"], "SESSION_NOT_OPEN")

        # Non-existent session
        missing = self.client.post(
            "/api/checkin",
            json={"session_id": 99999, "code_or_token": "TKN-LIVE01", "idempotency_key": "missing-1"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.get_json()["code"], "INVALID_SESSION")

    def test_05_maximum_seat_capacity_enforcement(self) -> None:
        org_client = self.app.test_client()
        org_csrf = self._login(org_client, "organizer_lead", "Organizer@EventSync2026")
        ses2_id = self._get_session_id("SES-002")  # max_seats=2, seeded checked_in_count=1

        # Issue an extra code for SES-002
        issue_res = org_client.post(
            "/api/tokens/issue",
            json={
                "session_id": ses2_id,
                "student_id": "STU-2026-888",
                "student_alias": "Capacity Tester",
                "department": "CSE",
                "ttl_seconds": 300,
            },
            headers={"X-CSRF-Token": org_csrf},
        )
        self.assertEqual(issue_res.status_code, 201)
        extra_token = issue_res.get_json()["token"]

        # Check in TKN-CAP001 -> fills seat 2 of 2
        chk1 = org_client.post(
            "/api/checkin",
            json={"session_id": ses2_id, "code_or_token": "TKN-CAP001", "idempotency_key": "cap-seat-2"},
            headers={"X-CSRF-Token": org_csrf},
        )
        self.assertEqual(chk1.status_code, 201)

        # Extra token exceeds max_seats -> 409 CAPACITY_FULL
        chk2 = org_client.post(
            "/api/checkin",
            json={"session_id": ses2_id, "code_or_token": extra_token, "idempotency_key": "cap-seat-3"},
            headers={"X-CSRF-Token": org_csrf},
        )
        self.assertEqual(chk2.status_code, 409)
        self.assertEqual(chk2.get_json()["code"], "CAPACITY_FULL")

    def test_06_two_kiosks_concurrent_same_checkin_one_accepted(self) -> None:
        """Demonstrate two kiosks submitting the same check-in simultaneously with 0 double counts."""
        ses1_id = self._get_session_id("SES-001")
        conn = open_connection(self.db_path)
        try:
            k1 = dict(conn.execute("SELECT * FROM users WHERE username = 'checker_kiosk1'").fetchone())
            k2 = dict(conn.execute("SELECT * FROM users WHERE username = 'checker_kiosk2'").fetchone())
        finally:
            conn.close()

        barrier = threading.Barrier(2)
        results: list[tuple[dict, int]] = []
        lock = threading.Lock()

        def worker(actor_dict: dict, kiosk_name: str, idem: str) -> None:
            barrier.wait()
            payload, code = process_checkin(
                actor=actor_dict,
                session_id=ses1_id,
                code_or_token="TKN-LIVE02",
                idempotency_key=idem,
                kiosk_label=kiosk_name,
                db_path=self.db_path,
            )
            with lock:
                results.append((payload, code))

        t1 = threading.Thread(target=worker, args=(k1, "Kiosk-Alpha", "race-kiosk-1"))
        t2 = threading.Thread(target=worker, args=(k2, "Kiosk-Beta", "race-kiosk-2"))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        codes = sorted(r[1] for r in results)
        self.assertEqual(codes, [201, 409], f"Expected exactly one 201 and one 409, got {results}")

        # Verify total reconciliation in DB
        conn = open_connection(self.db_path)
        try:
            cap = conn.execute("SELECT checked_in_count FROM capacities WHERE session_id = ?", (ses1_id,)).fetchone()
            cnt = conn.execute("SELECT COUNT(*) AS c FROM checkins WHERE session_id = ?", (ses1_id,)).fetchone()
            self.assertEqual(int(cap["checked_in_count"]), int(cnt["c"]))
            self.assertEqual(int(cnt["c"]), 2)  # 1 seeded + 1 accepted from concurrent race
        finally:
            conn.close()

    def test_07_rbac_csrf_and_direct_url_bypass_blocked(self) -> None:
        # Unauthenticated API returns 401
        unauth = self.client.get("/api/live/summary")
        self.assertEqual(unauth.status_code, 401)

        # Participant cannot access organizer, kiosk, audit, or API checkin
        part_client = self.app.test_client()
        part_csrf = self._login(part_client, "participant_01", "Participant@EventSync2026")
        self.assertEqual(part_client.get("/organizer").status_code, 403)
        self.assertEqual(part_client.get("/kiosk").status_code, 403)
        self.assertEqual(part_client.get("/audit").status_code, 403)
        self.assertEqual(
            part_client.post(
                "/api/checkin",
                json={"session_id": 1, "code_or_token": "TKN-LIVE01", "idempotency_key": "bypass-1"},
                headers={"X-CSRF-Token": part_csrf},
            ).status_code,
            403,
        )

        # Missing CSRF token is blocked with 403
        chk_client = self.app.test_client()
        self._login(chk_client, "checker_kiosk1", "Checker@EventSync2026")
        no_csrf = chk_client.post(
            "/api/checkin",
            json={"session_id": 1, "code_or_token": "TKN-LIVE01", "idempotency_key": "nocsrf-1"},
        )
        self.assertEqual(no_csrf.status_code, 403)

        # Checker cannot access organizer console or CSV export
        self.assertEqual(chk_client.get("/organizer").status_code, 403)
        self.assertEqual(chk_client.get("/audit/export").status_code, 403)

    def test_08_participant_token_refresh_optimistic_lock_and_filters(self) -> None:
        part_client = self.app.test_client()
        part_csrf = self._login(part_client, "participant_01", "Participant@EventSync2026")
        ses1_id = self._get_session_id("SES-001")

        # Participant refreshes own short-lived token
        tok_res = part_client.post(
            "/api/tokens/issue",
            json={"session_id": ses1_id},
            headers={"X-CSRF-Token": part_csrf},
        )
        self.assertEqual(tok_res.status_code, 201)
        self.assertTrue(tok_res.get_json()["token"].startswith("TKN-"))

        # Organizer optimistic lock prevents stale update
        org_client = self.app.test_client()
        org_csrf = self._login(org_client, "organizer_lead", "Organizer@EventSync2026")
        upd1 = org_client.patch(
            f"/api/sessions/{ses1_id}",
            json={"status": "OPEN", "max_seats": 35, "version": 1},
            headers={"X-CSRF-Token": org_csrf},
        )
        self.assertEqual(upd1.status_code, 200)

        stale_upd = org_client.patch(
            f"/api/sessions/{ses1_id}",
            json={"status": "PAUSED", "max_seats": 35, "version": 1},
            headers={"X-CSRF-Token": org_csrf},
        )
        self.assertEqual(stale_upd.status_code, 409)
        self.assertEqual(stale_upd.get_json()["code"], "VERSION_CONFLICT")

        # Server-side search filter works
        filtered = org_client.get("/api/live/summary?status=OPEN&q=Flask").get_json()
        self.assertEqual(len(filtered["sessions"]), 1)
        self.assertEqual(filtered["sessions"][0]["session_code"], "SES-001")

    def test_09_all_html_pages_render_cleanly(self) -> None:
        org_client = self.app.test_client()
        self._login(org_client, "organizer_lead", "Organizer@EventSync2026")
        for path in ("/dashboard", "/kiosk", "/kiosk?session_id=1", "/participant", "/organizer", "/audit"):
            resp = org_client.get(path)
            self.assertEqual(resp.status_code, 200, f"Expected 200 for {path}")
            self.assertIn(b'id="theme-toggle-btn"', resp.data)

        css_resp = org_client.get("/static/css/royal.css")
        self.assertEqual(css_resp.status_code, 200)
        self.assertIn(b'html[data-theme="dark"]', css_resp.data)

        chk_client = self.app.test_client()
        self._login(chk_client, "checker_kiosk1", "Checker@EventSync2026")
        self.assertEqual(chk_client.get("/kiosk").status_code, 200)
        self.assertEqual(chk_client.get("/dashboard").status_code, 200)
        self.assertEqual(chk_client.get("/audit").status_code, 200)

        part_client = self.app.test_client()
        self._login(part_client, "participant_01", "Participant@EventSync2026")
        self.assertEqual(part_client.get("/participant").status_code, 200)
        self.assertEqual(part_client.get("/dashboard").status_code, 200)
        self.assertEqual(part_client.get("/nonexistent-route").status_code, 404)

    def test_10_participant_self_registration_and_slide_ui(self) -> None:
        reg_page = self.client.get("/register")
        self.assertEqual(reg_page.status_code, 200)
        self.assertIn(b"data-slide-deck", reg_page.data)
        csrf = self._extract_csrf(reg_page.data)

        # Register new synthetic participant account
        reg_resp = self.client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "display_name": "Kavya N.",
                "student_id": "STU-2026-099",
                "username": "kavya_2026",
                "department": "CSE - Batch A",
                "password": "StrongPass@2026",
            },
            follow_redirects=True,
        )
        self.assertEqual(reg_resp.status_code, 200)
        self.assertIn(b"My Workshop Passes", reg_resp.data)

        # Self-registered participant cannot escalate to organizer or checker routes
        self.assertEqual(self.client.get("/organizer").status_code, 403)
        self.assertEqual(self.client.get("/kiosk").status_code, 403)

        # Dashboard renders slide deck, SVG attendance ring, and seat-dot map
        dash = self.client.get("/dashboard")
        self.assertEqual(dash.status_code, 200)
        self.assertIn(b"data-slide-deck", dash.data)
        self.assertIn(b"ring-progress", dash.data)
        self.assertIn(b"seat-dot-grid", dash.data)

        # AI slide images are served cleanly
        for img_name in ("slide-pass.jpg", "slide-kiosk.jpg", "slide-live.jpg"):
            img_resp = self.client.get(f"/static/img/{img_name}")
            self.assertEqual(img_resp.status_code, 200, f"Missing static image {img_name}")


if __name__ == "__main__":
    unittest.main()
