"""Core business services for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from flask import current_app

from db import get_db, immediate_transaction, notify_live_update, utc_now, utc_now_iso
from security import validate_text


def _parse_iso(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _next_code(conn: sqlite3.Connection, table: str, column: str, prefix: str) -> str:
    row = conn.execute(f"SELECT COALESCE(MAX(id), 0) + 1 AS nxt FROM {table}").fetchone()
    num = int(row["nxt"]) if row else 1
    candidate = f"{prefix}-{num:03d}"
    exists = conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (candidate,)).fetchone()
    if exists:
        candidate = f"{prefix}-{secrets.token_hex(3).upper()}"
    return candidate


def _insert_audit(
    conn: sqlite3.Connection,
    action: str,
    actor: dict[str, Any],
    target_type: str,
    target_id: str,
    old_state: str,
    new_state: str,
    result: str,
    reason: str = "",
) -> str:
    audit_code = f"AUD-{secrets.token_hex(4).upper()}"
    conn.execute(
        """
        INSERT INTO audit_entries (
            audit_code, action, actor_username, actor_role,
            target_type, target_id, old_state, new_state, result, reason, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            audit_code,
            action,
            actor["username"],
            actor["role"],
            target_type,
            str(target_id),
            old_state,
            new_state,
            result,
            reason,
            utc_now_iso(),
        ),
    )
    return audit_code


def create_event(
    actor: dict[str, Any],
    title: str,
    description: str,
    venue: str,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Create a workshop event."""
    clean_title = validate_text(title, "Event title", 3, 120)
    clean_desc = validate_text(description or "Live Workshop Event", "Description", 1, 300)
    clean_venue = validate_text(venue, "Venue", 2, 120)
    now = utc_now_iso()

    with immediate_transaction(db_path) as conn:
        event_code = _next_code(conn, "events", "event_code", "EVT")
        cur = conn.execute(
            """
            INSERT INTO events (event_code, title, description, venue, status, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
            """,
            (event_code, clean_title, clean_desc, clean_venue, actor["id"], now, now),
        )
        event_id = cur.lastrowid
        _insert_audit(
            conn,
            action="EVENT_CREATE",
            actor=actor,
            target_type="EVENT",
            target_id=event_code,
            old_state="NONE",
            new_state=json.dumps({"title": clean_title, "venue": clean_venue, "status": "ACTIVE"}),
            result="ACCEPTED",
            reason="Event created",
        )
    notify_live_update()
    return {"id": event_id, "event_code": event_code, "title": clean_title, "venue": clean_venue, "status": "ACTIVE"}


def create_session(
    actor: dict[str, Any],
    event_id: int,
    title: str,
    track: str,
    room: str,
    start_time: str,
    end_time: str,
    max_seats: int,
    status: str = "OPEN",
    db_path: str | None = None,
) -> dict[str, Any]:
    """Create a workshop session and initialize its seat capacity record."""
    clean_title = validate_text(title, "Session title", 3, 120)
    clean_track = validate_text(track or "General", "Track", 2, 60)
    clean_room = validate_text(room, "Room", 2, 60)
    clean_start = validate_text(start_time, "Start time", 4, 40)
    clean_end = validate_text(end_time, "End time", 4, 40)
    if status not in ("OPEN", "PAUSED", "CLOSED"):
        raise ValueError("Session status must be OPEN, PAUSED, or CLOSED.")
    if int(max_seats) <= 0 or int(max_seats) > 2000:
        raise ValueError("Max seats must be between 1 and 2000.")

    now = utc_now_iso()
    with immediate_transaction(db_path) as conn:
        event_row = conn.execute("SELECT id, event_code FROM events WHERE id = ?", (event_id,)).fetchone()
        if not event_row:
            raise LookupError("Selected event does not exist.")

        session_code = _next_code(conn, "sessions", "session_code", "SES")
        cur = conn.execute(
            """
            INSERT INTO sessions (
                event_id, session_code, title, track, room,
                start_time, end_time, status, version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (event_id, session_code, clean_title, clean_track, clean_room, clean_start, clean_end, status, now, now),
        )
        session_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO capacities (session_id, max_seats, checked_in_count, updated_at)
            VALUES (?, ?, 0, ?)
            """,
            (session_id, int(max_seats), now),
        )
        _insert_audit(
            conn,
            action="SESSION_CREATE",
            actor=actor,
            target_type="SESSION",
            target_id=session_code,
            old_state="NONE",
            new_state=json.dumps({"title": clean_title, "room": clean_room, "max_seats": int(max_seats), "status": status}),
            result="ACCEPTED",
            reason="Session and capacity initialized",
        )
    notify_live_update()
    return {
        "id": session_id,
        "session_code": session_code,
        "title": clean_title,
        "max_seats": int(max_seats),
        "status": status,
    }


def update_session(
    actor: dict[str, Any],
    session_id: int,
    status: str,
    max_seats: int,
    room: str | None = None,
    expected_version: int | None = None,
    db_path: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Update session status, room, or seat capacity with optimistic concurrency check."""
    if status not in ("OPEN", "PAUSED", "CLOSED"):
        return {"error": "Invalid session status.", "code": "INVALID_STATUS"}, 400
    if int(max_seats) <= 0 or int(max_seats) > 2000:
        return {"error": "Max seats must be between 1 and 2000.", "code": "INVALID_CAPACITY"}, 400

    now = utc_now_iso()
    with immediate_transaction(db_path) as conn:
        row = conn.execute(
            """
            SELECT s.*, c.max_seats, c.checked_in_count
            FROM sessions s
            JOIN capacities c ON c.session_id = s.id
            WHERE s.id = ?
            """,
            (session_id,),
        ).fetchone()
        if not row:
            return {"error": "Session not found.", "code": "SESSION_NOT_FOUND"}, 404

        if expected_version is not None and int(expected_version) != int(row["version"]):
            _insert_audit(
                conn,
                action="SESSION_UPDATE",
                actor=actor,
                target_type="SESSION",
                target_id=row["session_code"],
                old_state=json.dumps({"version": row["version"], "status": row["status"], "max_seats": row["max_seats"]}),
                new_state=json.dumps({"expected_version": expected_version, "status": status, "max_seats": max_seats}),
                result="REJECTED",
                reason="Stale version conflict on session update",
            )
            return {
                "error": "Session was modified by another organizer. Refresh and try again.",
                "code": "VERSION_CONFLICT",
            }, 409

        if int(max_seats) < int(row["checked_in_count"]):
            _insert_audit(
                conn,
                action="SESSION_UPDATE",
                actor=actor,
                target_type="SESSION",
                target_id=row["session_code"],
                old_state=json.dumps({"max_seats": row["max_seats"], "checked_in": row["checked_in_count"]}),
                new_state=json.dumps({"max_seats": int(max_seats)}),
                result="REJECTED",
                reason="Cannot reduce capacity below current checked-in count",
            )
            return {
                "error": f"Cannot set max seats ({max_seats}) below current check-ins ({row['checked_in_count']}).",
                "code": "CAPACITY_BELOW_ATTENDANCE",
            }, 400

        new_room = validate_text(room, "Room", 2, 60) if room else row["room"]
        new_version = int(row["version"]) + 1
        conn.execute(
            """
            UPDATE sessions
            SET status = ?, room = ?, version = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, new_room, new_version, now, session_id),
        )
        conn.execute(
            "UPDATE capacities SET max_seats = ?, updated_at = ? WHERE session_id = ?",
            (int(max_seats), now, session_id),
        )
        _insert_audit(
            conn,
            action="SESSION_UPDATE",
            actor=actor,
            target_type="SESSION",
            target_id=row["session_code"],
            old_state=json.dumps({"status": row["status"], "room": row["room"], "max_seats": row["max_seats"]}),
            new_state=json.dumps({"status": status, "room": new_room, "max_seats": int(max_seats)}),
            result="ACCEPTED",
            reason="Session configuration updated",
        )
    notify_live_update()
    return {
        "session_id": session_id,
        "session_code": row["session_code"],
        "status": status,
        "room": new_room,
        "max_seats": int(max_seats),
        "version": new_version,
    }, 200


def issue_participant_code(
    actor: dict[str, Any],
    session_id: int,
    student_id: str,
    student_alias: str,
    department: str = "CSE",
    ttl_seconds: int | None = None,
    user_id: int | None = None,
    db_path: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Issue or refresh a short-lived check-in token for a participant in a session."""
    clean_sid = validate_text(student_id, "Student ID", 3, 40).upper()
    clean_alias = validate_text(student_alias, "Participant Alias", 2, 60)
    clean_dept = validate_text(department or "General", "Department", 2, 40)

    ttl = int(ttl_seconds if ttl_seconds is not None else current_app.config.get("TOKEN_TTL_SECONDS", 180))
    if ttl < 10 or ttl > 86400:
        return {"error": "Token TTL must be between 10 and 86400 seconds.", "code": "INVALID_TTL"}, 400

    now_dt = utc_now()
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires_iso = (now_dt + timedelta(seconds=ttl)).strftime("%Y-%m-%dT%H:%M:%SZ")

    with immediate_transaction(db_path) as conn:
        ses = conn.execute(
            "SELECT id, event_id, session_code, status FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if not ses:
            return {"error": "Session not found.", "code": "SESSION_NOT_FOUND"}, 404
        if ses["status"] == "CLOSED":
            return {"error": "Cannot issue check-in tokens for a closed session.", "code": "SESSION_CLOSED"}, 400

        existing = conn.execute(
            """
            SELECT * FROM participant_codes
            WHERE session_id = ? AND student_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (session_id, clean_sid),
        ).fetchone()

        new_token = f"TKN-{secrets.token_hex(3).upper()}"

        if existing and existing["is_revoked"] == 0:
            already_checked = conn.execute(
                "SELECT 1 FROM checkins WHERE session_id = ? AND participant_code_id = ?",
                (session_id, existing["id"]),
            ).fetchone()
            if already_checked:
                return {
                    "error": "Participant is already checked in to this session.",
                    "code": "ALREADY_CHECKED_IN",
                }, 409

            conn.execute(
                """
                UPDATE participant_codes
                SET token = ?, expires_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_token, expires_iso, now_iso, existing["id"]),
            )
            _insert_audit(
                conn,
                action="TOKEN_REFRESH",
                actor=actor,
                target_type="PARTICIPANT_CODE",
                target_id=existing["code"],
                old_state=json.dumps({"token": existing["token"], "expires_at": existing["expires_at"]}),
                new_state=json.dumps({"token": new_token, "expires_at": expires_iso, "ttl_seconds": ttl}),
                result="ACCEPTED",
                reason="Short-lived check-in token refreshed",
            )
            result = {
                "id": existing["id"],
                "code": existing["code"],
                "token": new_token,
                "session_id": session_id,
                "session_code": ses["session_code"],
                "student_id": clean_sid,
                "student_alias": existing["student_alias"],
                "expires_at": expires_iso,
                "ttl_seconds": ttl,
            }
        else:
            code = _next_code(conn, "participant_codes", "code", "EVS")
            cur = conn.execute(
                """
                INSERT INTO participant_codes (
                    code, token, event_id, session_id, user_id,
                    student_id, student_alias, department, expires_at,
                    is_revoked, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    code,
                    new_token,
                    ses["event_id"],
                    session_id,
                    user_id,
                    clean_sid,
                    clean_alias,
                    clean_dept,
                    expires_iso,
                    now_iso,
                    now_iso,
                ),
            )
            _insert_audit(
                conn,
                action="TOKEN_ISSUE",
                actor=actor,
                target_type="PARTICIPANT_CODE",
                target_id=code,
                old_state="NONE",
                new_state=json.dumps({"token": new_token, "session": ses["session_code"], "expires_at": expires_iso}),
                result="ACCEPTED",
                reason="Participant code and short-lived token issued",
            )
            result = {
                "id": cur.lastrowid,
                "code": code,
                "token": new_token,
                "session_id": session_id,
                "session_code": ses["session_code"],
                "student_id": clean_sid,
                "student_alias": clean_alias,
                "expires_at": expires_iso,
                "ttl_seconds": ttl,
            }

    notify_live_update()
    return result, 201


def revoke_participant_code(
    actor: dict[str, Any],
    code_id: int,
    reason: str = "Revoked by organizer",
    db_path: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Revoke a participant code so it can no longer be checked in."""
    clean_reason = validate_text(reason or "Revoked by organizer", "Revocation reason", 2, 160)
    now = utc_now_iso()
    with immediate_transaction(db_path) as conn:
        row = conn.execute("SELECT * FROM participant_codes WHERE id = ?", (code_id,)).fetchone()
        if not row:
            return {"error": "Participant code not found.", "code": "CODE_NOT_FOUND"}, 404
        if row["is_revoked"] == 1:
            return {"error": "Participant code is already revoked.", "code": "ALREADY_REVOKED"}, 409

        conn.execute(
            """
            UPDATE participant_codes
            SET is_revoked = 1, revoked_reason = ?, revoked_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (clean_reason, now, now, code_id),
        )
        _insert_audit(
            conn,
            action="TOKEN_REVOKE",
            actor=actor,
            target_type="PARTICIPANT_CODE",
            target_id=row["code"],
            old_state=json.dumps({"is_revoked": 0}),
            new_state=json.dumps({"is_revoked": 1, "reason": clean_reason}),
            result="ACCEPTED",
            reason=clean_reason,
        )
    notify_live_update()
    return {"id": code_id, "code": row["code"], "is_revoked": 1, "reason": clean_reason}, 200


def process_checkin(
    actor: dict[str, Any],
    session_id: int,
    code_or_token: str,
    idempotency_key: str,
    kiosk_label: str = "Kiosk-Main",
    db_path: str | None = None,
) -> tuple[dict[str, Any], int]:
    """
    Atomically validate and record a workshop check-in.

    Guarantees:
    - Idempotent replay for identical idempotency_key + payload
    - 0 double-counted check-ins via BEGIN IMMEDIATE + UNIQUE(session_id, participant_code_id)
    - Enforces session OPEN state, non-revoked code, non-expired token, and seat capacity
    - Audits every ACCEPTED, REJECTED, and IDEMPOTENT_REPLAY outcome
    """
    clean_code = (code_or_token or "").strip().upper()
    clean_idem = (idempotency_key or "").strip()
    clean_kiosk = validate_text(kiosk_label or "Kiosk-Main", "Kiosk label", 2, 40)

    if not clean_code:
        return {"error": "Check-in code or token is required.", "code": "MISSING_CODE"}, 400
    if not clean_idem or len(clean_idem) > 100:
        return {"error": "Valid idempotency key is required.", "code": "MISSING_IDEMPOTENCY_KEY"}, 400

    fingerprint = f"{session_id}:{clean_code}"
    now_dt = utc_now()
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _reject(
        conn: sqlite3.Connection,
        status_code: int,
        err_code: str,
        message: str,
        target_id: str,
        old_state: str = "",
        new_state: str = "",
        save_idem: bool = False,
    ) -> tuple[dict[str, Any], int]:
        payload = {"error": message, "code": err_code, "session_id": session_id, "submitted_code": clean_code}
        _insert_audit(
            conn,
            action="CHECKIN_SUBMIT",
            actor=actor,
            target_type="CHECKIN",
            target_id=target_id,
            old_state=old_state,
            new_state=new_state or err_code,
            result="REJECTED",
            reason=f"{err_code}: {message}",
        )
        if save_idem:
            conn.execute(
                """
                INSERT OR IGNORE INTO idempotency_records (
                    idempotency_key, action, request_fingerprint, status_code, response_json, created_at
                ) VALUES (?, 'CHECKIN_SUBMIT', ?, ?, ?, ?)
                """,
                (clean_idem, fingerprint, status_code, json.dumps(payload), now_iso),
            )
        return payload, status_code

    with immediate_transaction(db_path) as conn:
        # 1. Idempotency lookup
        idem_row = conn.execute(
            "SELECT * FROM idempotency_records WHERE idempotency_key = ?",
            (clean_idem,),
        ).fetchone()
        if idem_row:
            if idem_row["request_fingerprint"] != fingerprint:
                return _reject(
                    conn,
                    409,
                    "IDEMPOTENCY_KEY_REUSE",
                    "Idempotency key was already used for a different check-in request.",
                    target_id=clean_code,
                )
            cached = json.loads(idem_row["response_json"])
            cached["idempotent_replay"] = True
            _insert_audit(
                conn,
                action="CHECKIN_SUBMIT",
                actor=actor,
                target_type="CHECKIN",
                target_id=clean_code,
                old_state="PROCESSED",
                new_state="REPLAY_SUPPRESSED",
                result="IDEMPOTENT_REPLAY",
                reason="Duplicate network retry safely replayed without recount",
            )
            return cached, int(idem_row["status_code"])

        # 2. Validate session
        ses = conn.execute(
            """
            SELECT s.*, c.max_seats, c.checked_in_count
            FROM sessions s
            JOIN capacities c ON c.session_id = s.id
            WHERE s.id = ?
            """,
            (session_id,),
        ).fetchone()
        if not ses:
            return _reject(conn, 404, "INVALID_SESSION", "Selected workshop session does not exist.", target_id=f"SES-{session_id}")
        if ses["status"] != "OPEN":
            return _reject(
                conn,
                400,
                "SESSION_NOT_OPEN",
                f"Session {ses['session_code']} is currently {ses['status']} and not accepting check-ins.",
                target_id=ses["session_code"],
                old_state=ses["status"],
            )

        # 3. Validate participant code / short-lived token
        pcode = conn.execute(
            """
            SELECT * FROM participant_codes
            WHERE UPPER(token) = ? OR UPPER(code) = ?
            ORDER BY id DESC LIMIT 1
            """,
            (clean_code, clean_code),
        ).fetchone()
        if not pcode:
            return _reject(conn, 404, "INVALID_CODE", f"No participant pass matches '{clean_code}'.", target_id=clean_code)

        if int(pcode["session_id"]) != int(session_id):
            return _reject(
                conn,
                400,
                "SESSION_MISMATCH",
                f"Code {pcode['code']} is registered for a different session, not {ses['session_code']}.",
                target_id=pcode["code"],
            )

        if int(pcode["is_revoked"]) == 1:
            return _reject(
                conn,
                403,
                "REVOKED_CODE",
                f"Code {pcode['code']} has been revoked ({pcode['revoked_reason'] or 'invalidated'}).",
                target_id=pcode["code"],
                old_state="REVOKED",
            )

        expires_dt = _parse_iso(pcode["expires_at"])
        if expires_dt <= now_dt:
            expired_secs = max(1, int((now_dt - expires_dt).total_seconds()))
            return _reject(
                conn,
                410,
                "EXPIRED_CODE",
                f"Check-in token for {pcode['code']} expired {expired_secs}s ago. Please refresh token.",
                target_id=pcode["code"],
                old_state=f"EXPIRED_{expired_secs}S_AGO",
            )

        # 4. Prevent repeat check-in / double scan
        existing_checkin = conn.execute(
            "SELECT checkin_code, checked_in_at, kiosk_label FROM checkins WHERE session_id = ? AND participant_code_id = ?",
            (session_id, pcode["id"]),
        ).fetchone()
        if existing_checkin:
            return _reject(
                conn,
                409,
                "DUPLICATE_CHECKIN",
                f"{pcode['student_alias']} ({pcode['code']}) already checked in at {existing_checkin['checked_in_at']} via {existing_checkin['kiosk_label']}.",
                target_id=pcode["code"],
                old_state="CHECKED_IN",
                new_state="CHECKED_IN",
                save_idem=True,
            )

        # 5. Enforce maximum seat capacity
        if int(ses["checked_in_count"]) >= int(ses["max_seats"]):
            return _reject(
                conn,
                409,
                "CAPACITY_FULL",
                f"Session {ses['session_code']} is at maximum capacity ({ses['checked_in_count']}/{ses['max_seats']}).",
                target_id=ses["session_code"],
                old_state=f"{ses['checked_in_count']}/{ses['max_seats']}",
            )

        # 6. Atomic commit of check-in + capacity increment + audit + idempotency
        checkin_code = _next_code(conn, "checkins", "checkin_code", "CHK")
        try:
            conn.execute(
                """
                INSERT INTO checkins (
                    checkin_code, session_id, participant_code_id, checked_in_by,
                    idempotency_key, status, kiosk_label, checked_in_at
                ) VALUES (?, ?, ?, ?, ?, 'ACCEPTED', ?, ?)
                """,
                (checkin_code, session_id, pcode["id"], actor["id"], clean_idem, clean_kiosk, now_iso),
            )
            conn.execute(
                """
                UPDATE capacities
                SET checked_in_count = checked_in_count + 1, updated_at = ?
                WHERE session_id = ? AND checked_in_count < max_seats
                """,
                (now_iso, session_id),
            )
        except sqlite3.IntegrityError as exc:
            return _reject(
                conn,
                409,
                "CONCURRENT_CONFLICT",
                f"Concurrent constraint prevented duplicate or over-capacity check-in ({exc}).",
                target_id=pcode["code"],
            )

        new_count = int(ses["checked_in_count"]) + 1
        response_payload = {
            "status": "ACCEPTED",
            "checkin_code": checkin_code,
            "session_id": session_id,
            "session_code": ses["session_code"],
            "session_title": ses["title"],
            "participant_code": pcode["code"],
            "student_id": pcode["student_id"],
            "student_alias": pcode["student_alias"],
            "kiosk_label": clean_kiosk,
            "checked_in_count": new_count,
            "max_seats": int(ses["max_seats"]),
            "checked_in_at": now_iso,
            "idempotent_replay": False,
        }
        _insert_audit(
            conn,
            action="CHECKIN_SUBMIT",
            actor=actor,
            target_type="CHECKIN",
            target_id=f"{ses['session_code']}:{pcode['code']}",
            old_state=json.dumps({"checked_in": False, "count": int(ses["checked_in_count"])}),
            new_state=json.dumps({"checked_in": True, "count": new_count, "kiosk": clean_kiosk}),
            result="ACCEPTED",
            reason=f"Checked in via {clean_kiosk}",
        )
        conn.execute(
            """
            INSERT INTO idempotency_records (
                idempotency_key, action, request_fingerprint, status_code, response_json, created_at
            ) VALUES (?, 'CHECKIN_SUBMIT', ?, 201, ?, ?)
            """,
            (clean_idem, fingerprint, json.dumps(response_payload), now_iso),
        )

    notify_live_update()
    return response_payload, 201


def get_live_summary(
    event_id: int | None = None,
    status: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """Build server-filtered live workshop check-in summary and reconciliation metrics."""
    db = get_db()
    events = [
        dict(r)
        for r in db.execute("SELECT id, event_code, title, description, venue, status FROM events ORDER BY id ASC").fetchall()
    ]

    clauses: list[str] = []
    params: list[Any] = []
    if event_id:
        clauses.append("s.event_id = ?")
        params.append(int(event_id))
    if status and status in ("OPEN", "PAUSED", "CLOSED"):
        clauses.append("s.status = ?")
        params.append(status)
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(s.title LIKE ? OR s.session_code LIKE ? OR s.track LIKE ? OR s.room LIKE ?)")
        params.extend([like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    session_rows = db.execute(
        f"""
        SELECT
            s.id, s.event_id, s.session_code, s.title, s.track, s.room,
            s.start_time, s.end_time, s.status, s.version, s.updated_at,
            e.event_code, e.title AS event_title,
            c.max_seats, c.checked_in_count,
            (c.max_seats - c.checked_in_count) AS remaining_seats
        FROM sessions s
        JOIN events e ON e.id = s.event_id
        JOIN capacities c ON c.session_id = s.id
        {where_sql}
        ORDER BY s.id ASC
        """,
        params,
    ).fetchall()

    sessions = []
    for row in session_rows:
        item = dict(row)
        max_s = int(item["max_seats"])
        chk_c = int(item["checked_in_count"])
        item["occupancy_pct"] = round((chk_c / max_s) * 100, 1) if max_s > 0 else 0.0
        sessions.append(item)

    recent_checkins = [
        dict(r)
        for r in db.execute(
            """
            SELECT
                ch.checkin_code, ch.kiosk_label, ch.checked_in_at, ch.status,
                s.session_code, s.title AS session_title,
                pc.code AS participant_code, pc.student_id, pc.student_alias, pc.department,
                u.username AS checker_username
            FROM checkins ch
            JOIN sessions s ON s.id = ch.session_id
            JOIN participant_codes pc ON pc.id = ch.participant_code_id
            JOIN users u ON u.id = ch.checked_in_by
            ORDER BY ch.id DESC
            LIMIT 12
            """
        ).fetchall()
    ]

    totals_row = db.execute(
        """
        SELECT
            COUNT(*) AS total_sessions,
            COALESCE(SUM(c.max_seats), 0) AS total_capacity,
            COALESCE(SUM(c.checked_in_count), 0) AS total_checked_in
        FROM capacities c
        """
    ).fetchone()
    checkin_count_row = db.execute("SELECT COUNT(*) AS cnt FROM checkins WHERE status = 'ACCEPTED'").fetchone()

    total_cap = int(totals_row["total_capacity"]) if totals_row else 0
    total_chk = int(totals_row["total_checked_in"]) if totals_row else 0
    stored_chk = int(checkin_count_row["cnt"]) if checkin_count_row else 0

    return {
        "server_time": utc_now_iso(),
        "events": events,
        "sessions": sessions,
        "recent_checkins": recent_checkins,
        "totals": {
            "total_sessions": int(totals_row["total_sessions"]) if totals_row else 0,
            "total_capacity": total_cap,
            "total_checked_in": total_chk,
            "remaining_seats": max(0, total_cap - total_chk),
            "occupancy_pct": round((total_chk / total_cap) * 100, 1) if total_cap > 0 else 0.0,
            "stored_unique_checkins": stored_chk,
            "reconciled": total_chk == stored_chk,
        },
    }


def get_audit_entries(
    result_filter: str | None = None,
    action_filter: str | None = None,
    q: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Query server-side filtered audit history entries."""
    clauses: list[str] = []
    params: list[Any] = []
    if result_filter and result_filter in ("ACCEPTED", "REJECTED", "DENIED", "IDEMPOTENT_REPLAY"):
        clauses.append("result = ?")
        params.append(result_filter)
    if action_filter and action_filter.strip():
        clauses.append("action = ?")
        params.append(action_filter.strip())
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(audit_code LIKE ? OR actor_username LIKE ? OR target_id LIKE ? OR reason LIKE ?)")
        params.extend([like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(min(max(1, int(limit)), 500))
    rows = get_db().execute(
        f"""
        SELECT * FROM audit_entries
        {where_sql}
        ORDER BY id DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def get_participant_codes(
    session_id: int | None = None,
    q: str | None = None,
    user_id: int | None = None,
) -> list[dict[str, Any]]:
    """List participant codes with optional session, search, or owner filter."""
    clauses: list[str] = []
    params: list[Any] = []
    if session_id:
        clauses.append("pc.session_id = ?")
        params.append(int(session_id))
    if user_id:
        clauses.append("pc.user_id = ?")
        params.append(int(user_id))
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(pc.code LIKE ? OR pc.token LIKE ? OR pc.student_id LIKE ? OR pc.student_alias LIKE ?)")
        params.extend([like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    now_iso = utc_now_iso()
    rows = get_db().execute(
        f"""
        SELECT
            pc.*,
            s.session_code, s.title AS session_title, s.status AS session_status, s.room,
            CASE WHEN ch.id IS NOT NULL THEN 1 ELSE 0 END AS is_checked_in,
            ch.checked_in_at,
            CASE WHEN pc.expires_at <= ? THEN 1 ELSE 0 END AS is_expired
        FROM participant_codes pc
        JOIN sessions s ON s.id = pc.session_id
        LEFT JOIN checkins ch ON ch.participant_code_id = pc.id AND ch.session_id = pc.session_id
        {where_sql}
        ORDER BY pc.id DESC
        """,
        [now_iso, *params],
    ).fetchall()
    return [dict(r) for r in rows]
