"""Reproducible synthetic seed data for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import argparse
import json
import os
from datetime import timedelta

from config import Config
from db import apply_migrations, immediate_transaction, open_connection, utc_now
from security import hash_password


def seed_database(db_path: str | None = None, reset: bool = False) -> bool:
    """Apply migrations and populate synthetic demo data if empty (or when reset=True)."""
    target_db = db_path or Config.DATABASE_PATH
    apply_migrations(target_db)

    conn_check = open_connection(target_db)
    try:
        if not reset:
            existing = conn_check.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            if existing and int(existing["cnt"]) > 0:
                return False
    finally:
        conn_check.close()

    org_pw = os.environ.get("SEED_ORGANIZER_PASSWORD", "Organizer@EventSync2026")
    chk_pw = os.environ.get("SEED_CHECKER_PASSWORD", "Checker@EventSync2026")
    part_pw = os.environ.get("SEED_PARTICIPANT_PASSWORD", "Participant@EventSync2026")

    now_dt = utc_now()
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    valid_exp = (now_dt + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    expired_20s = (now_dt - timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")

    with immediate_transaction(target_db) as conn:
        if reset:
            for table in (
                "audit_entries",
                "idempotency_records",
                "checkins",
                "participant_codes",
                "capacities",
                "sessions",
                "events",
                "users",
            ):
                conn.execute(f"DELETE FROM {table}")

        # 1. Synthetic users across all 3 roles
        users = [
            ("organizer_lead", "Meera Nair (Organizer)", "organizer", "ORG-2026-01", "Event Operations", hash_password(org_pw)),
            ("checker_kiosk1", "Karthik V. (Kiosk Alpha)", "checker", "CHK-2026-01", "Volunteer Corps", hash_password(chk_pw)),
            ("checker_kiosk2", "Divya S. (Kiosk Beta)", "checker", "CHK-2026-02", "Volunteer Corps", hash_password(chk_pw)),
            ("participant_01", "Roshan K. (Participant)", "participant", "STU-2026-001", "CSE - Batch A", hash_password(part_pw)),
        ]
        for uname, dname, role, sid, dept, pw_hash in users:
            conn.execute(
                """
                INSERT INTO users (username, display_name, role, student_id, department, password_hash, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (uname, dname, role, sid, dept, pw_hash, now_iso),
            )

        org_id = conn.execute("SELECT id FROM users WHERE username = 'organizer_lead'").fetchone()["id"]
        chk1_id = conn.execute("SELECT id FROM users WHERE username = 'checker_kiosk1'").fetchone()["id"]
        part_id = conn.execute("SELECT id FROM users WHERE username = 'participant_01'").fetchone()["id"]

        # 2. Event
        conn.execute(
            """
            INSERT INTO events (event_code, title, description, venue, status, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
            """,
            (
                "EVT-001",
                "Cybernaut Royal Workshop Series 2026",
                "Multi-track hands-on engineering workshops with live seat tracking and token-verified check-in.",
                "Royal Lavender Innovation Wing",
                org_id,
                now_iso,
                now_iso,
            ),
        )
        event_id = conn.execute("SELECT id FROM events WHERE event_code = 'EVT-001'").fetchone()["id"]

        # 3. Sessions & Capacities
        session_defs = [
            ("SES-001", "Flask Real-Time Systems Lab", "Backend Engineering", "Hall Lavender A", "09:30", "11:30", "OPEN", 30, 1),
            ("SES-002", "Concurrency & Atomic API Clinic", "Security & Scale", "Hall Gold B", "11:45", "13:15", "OPEN", 2, 1),
            ("SES-003", "Normalized Database Schema Lab", "Data Architecture", "Studio C", "14:00", "15:30", "PAUSED", 25, 0),
            ("SES-004", "Morning Keynote & Orientation", "Plenary", "Grand Auditorium", "08:30", "09:15", "CLOSED", 50, 0),
        ]
        ses_ids: dict[str, int] = {}
        for scode, title, track, room, st, et, status, max_seats, chk_cnt in session_defs:
            cur = conn.execute(
                """
                INSERT INTO sessions (event_id, session_code, title, track, room, start_time, end_time, status, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (event_id, scode, title, track, room, st, et, status, now_iso, now_iso),
            )
            sid = int(cur.lastrowid)
            ses_ids[scode] = sid
            conn.execute(
                "INSERT INTO capacities (session_id, max_seats, checked_in_count, updated_at) VALUES (?, ?, ?, ?)",
                (sid, max_seats, chk_cnt, now_iso),
            )

        # 4. Participant Codes (synthetic minimal metadata only)
        code_defs = [
            ("EVS-1001", "TKN-LIVE01", ses_ids["SES-001"], part_id, "STU-2026-001", "Roshan K.", "CSE - Batch A", valid_exp, 0, None, None),
            ("EVS-1002", "TKN-LIVE02", ses_ids["SES-001"], None, "STU-2026-002", "Ananya R.", "IT - Batch B", valid_exp, 0, None, None),
            ("EVS-1003", "TKN-CAP001", ses_ids["SES-002"], None, "STU-2026-003", "Vikram T.", "ECE - Batch A", valid_exp, 0, None, None),
            ("EVS-1004", "TKN-USED01", ses_ids["SES-002"], None, "STU-2026-004", "Priya M.", "CSE - Batch B", valid_exp, 0, None, None),
            ("EVS-1005", "TKN-USED02", ses_ids["SES-001"], None, "STU-2026-005", "Sanjay D.", "AI&DS - Batch A", valid_exp, 0, None, None),
            ("EVS-EXP20", "TKN-EXP20S", ses_ids["SES-001"], None, "STU-2026-006", "Neha P.", "CSE - Batch C", expired_20s, 0, None, None),
            ("EVS-REV01", "TKN-REVOKED", ses_ids["SES-001"], None, "STU-2026-007", "Arjun B.", "MECH - Batch A", valid_exp, 1, "Badge re-issued by organizer", now_iso),
        ]
        pcode_ids: dict[str, int] = {}
        for code, token, sid, uid, stuid, alias, dept, exp, revoked, rev_reason, rev_at in code_defs:
            cur = conn.execute(
                """
                INSERT INTO participant_codes (
                    code, token, event_id, session_id, user_id,
                    student_id, student_alias, department, expires_at,
                    is_revoked, revoked_reason, revoked_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, token, event_id, sid, uid, stuid, alias, dept, exp, revoked, rev_reason, rev_at, now_iso, now_iso),
            )
            pcode_ids[code] = int(cur.lastrowid)

        # 5. Initial Check-ins matching capacities (SES-001: 1, SES-002: 1)
        conn.execute(
            """
            INSERT INTO checkins (checkin_code, session_id, participant_code_id, checked_in_by, idempotency_key, status, kiosk_label, checked_in_at)
            VALUES ('CHK-001', ?, ?, ?, 'seed-idem-001', 'ACCEPTED', 'Kiosk-Alpha', ?)
            """,
            (ses_ids["SES-001"], pcode_ids["EVS-1005"], chk1_id, now_iso),
        )
        conn.execute(
            """
            INSERT INTO checkins (checkin_code, session_id, participant_code_id, checked_in_by, idempotency_key, status, kiosk_label, checked_in_at)
            VALUES ('CHK-002', ?, ?, ?, 'seed-idem-002', 'ACCEPTED', 'Kiosk-Alpha', ?)
            """,
            (ses_ids["SES-002"], pcode_ids["EVS-1004"], chk1_id, now_iso),
        )

        # 6. Initial Audit Entries
        audit_seed = [
            ("AUD-SEED001", "EVENT_CREATE", "organizer_lead", "organizer", "EVENT", "EVT-001", "NONE", json.dumps({"status": "ACTIVE"}), "ACCEPTED", "Seeded flagship event"),
            ("AUD-SEED002", "CHECKIN_SUBMIT", "checker_kiosk1", "checker", "CHECKIN", "SES-001:EVS-1005", json.dumps({"checked_in": False}), json.dumps({"checked_in": True, "count": 1}), "ACCEPTED", "Seeded initial check-in"),
            ("AUD-SEED003", "CHECKIN_SUBMIT", "checker_kiosk1", "checker", "CHECKIN", "SES-002:EVS-1004", json.dumps({"checked_in": False}), json.dumps({"checked_in": True, "count": 1}), "ACCEPTED", "Seeded initial check-in"),
            ("AUD-SEED004", "TOKEN_REVOKE", "organizer_lead", "organizer", "PARTICIPANT_CODE", "EVS-REV01", json.dumps({"is_revoked": 0}), json.dumps({"is_revoked": 1}), "ACCEPTED", "Badge re-issued by organizer"),
        ]
        for acode, action, actor, role, ttype, tid, old_s, new_s, res, reason in audit_seed:
            conn.execute(
                """
                INSERT INTO audit_entries (
                    audit_code, action, actor_username, actor_role,
                    target_type, target_id, old_state, new_state, result, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (acode, action, actor, role, ttype, tid, old_s, new_s, res, reason, now_iso),
            )
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed EventSync database with synthetic workshop data.")
    parser.add_argument("--reset", action="store_true", help="Clear existing data before seeding.")
    args = parser.parse_args()
    seeded = seed_database(reset=args.reset)
    print("Database seeded successfully." if seeded else "Database already contains data (use --reset to reseed).")
