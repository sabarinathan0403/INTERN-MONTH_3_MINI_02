"""JSON & SSE real-time API endpoints for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import json
import uuid

from flask import Blueprint, Response, current_app, g, jsonify, request, stream_with_context

from db import get_live_revision, open_connection, wait_for_live_update
from security import login_required, roles_required
from services import (
    create_event,
    create_session,
    get_audit_entries,
    get_live_summary,
    issue_participant_code,
    process_checkin,
    revoke_participant_code,
    update_session,
)

api_bp = Blueprint("api", __name__, url_prefix="/api")


@api_bp.route("/health", methods=["GET"])
def health():
    """Lightweight unauthenticated health probe."""
    return jsonify({"status": "ok", "service": "EventSync - Live Workshop Check-In"})


@api_bp.route("/live/summary", methods=["GET"])
@login_required
def live_summary():
    """Return server-filtered live workshop summary JSON."""
    event_id = request.args.get("event_id", type=int)
    status = request.args.get("status", "").strip().upper() or None
    q = request.args.get("q", "").strip()
    return jsonify(get_live_summary(event_id=event_id, status=status, q=q))


@api_bp.route("/stream/live", methods=["GET"])
@login_required
def stream_live():
    """Server-Sent Events stream pushing live check-in & capacity updates."""
    event_id = request.args.get("event_id", type=int)
    status = request.args.get("status", "").strip().upper() or None
    q = request.args.get("q", "").strip()
    app_obj = current_app._get_current_object()

    def event_stream():
        last_rev = -1
        # Initial snapshot pushed immediately upon SSE connect
        while True:
            with app_obj.app_context():
                summary = get_live_summary(event_id=event_id, status=status, q=q)
            payload = json.dumps(summary)
            yield f"event: summary\ndata: {payload}\n\n"
            last_rev = get_live_revision()
            # Wait up to 4 seconds for next mutation, otherwise send fresh heartbeat summary
            wait_for_live_update(last_rev, timeout=4.0)

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@api_bp.route("/checkin", methods=["POST"])
@roles_required("checker", "organizer")
def api_checkin():
    """Atomic, idempotent check-in endpoint for live kiosks."""
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        session_id = int(data.get("session_id", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid numeric session_id is required.", "code": "INVALID_SESSION_ID"}), 400

    code_or_token = str(data.get("code_or_token") or data.get("token") or data.get("code") or "")
    idempotency_key = str(data.get("idempotency_key") or uuid.uuid4())
    kiosk_label = str(data.get("kiosk_label") or g.current_user["display_name"][:32])

    try:
        payload, status_code = process_checkin(
            actor=g.current_user,
            session_id=session_id,
            code_or_token=code_or_token,
            idempotency_key=idempotency_key,
            kiosk_label=kiosk_label,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "VALIDATION_ERROR"}), 400
    return jsonify(payload), status_code


@api_bp.route("/tokens/issue", methods=["POST"])
@login_required
def api_issue_token():
    """Issue or refresh a short-lived check-in token."""
    user = g.current_user
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        session_id = int(data.get("session_id", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid numeric session_id is required.", "code": "INVALID_SESSION_ID"}), 400

    if user["role"] == "participant":
        # Participants can only issue/refresh tokens for their own student ID
        student_id = user["student_id"]
        student_alias = user["display_name"].replace(" (Participant)", "")
        department = user["department"]
        ttl_seconds = None
        owner_uid = user["id"]
    elif user["role"] == "organizer":
        student_id = str(data.get("student_id") or "")
        student_alias = str(data.get("student_alias") or "")
        department = str(data.get("department") or "CSE")
        ttl_raw = data.get("ttl_seconds")
        ttl_seconds = int(ttl_raw) if ttl_raw not in (None, "") else None
        owner_uid = None
    else:
        return jsonify({"error": "Checkers cannot issue participant tokens.", "code": "FORBIDDEN"}), 403

    try:
        payload, status_code = issue_participant_code(
            actor=user,
            session_id=session_id,
            student_id=student_id,
            student_alias=student_alias,
            department=department,
            ttl_seconds=ttl_seconds,
            user_id=owner_uid,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "VALIDATION_ERROR"}), 400
    return jsonify(payload), status_code


@api_bp.route("/tokens/<int:code_id>/revoke", methods=["POST"])
@roles_required("organizer")
def api_revoke_token(code_id: int):
    """Revoke a participant code."""
    data = request.get_json(silent=True) or request.form.to_dict()
    reason = str(data.get("reason") or "Revoked by organizer")
    try:
        payload, status_code = revoke_participant_code(g.current_user, code_id=code_id, reason=reason)
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "VALIDATION_ERROR"}), 400
    return jsonify(payload), status_code


@api_bp.route("/events", methods=["POST"])
@roles_required("organizer")
def api_create_event():
    """Create a workshop event."""
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        res = create_event(
            actor=g.current_user,
            title=str(data.get("title") or ""),
            description=str(data.get("description") or ""),
            venue=str(data.get("venue") or ""),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "VALIDATION_ERROR"}), 400
    return jsonify(res), 201


@api_bp.route("/sessions", methods=["POST"])
@roles_required("organizer")
def api_create_session():
    """Create a workshop session and capacity row."""
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        res = create_session(
            actor=g.current_user,
            event_id=int(data.get("event_id", 0)),
            title=str(data.get("title") or ""),
            track=str(data.get("track") or "Workshop"),
            room=str(data.get("room") or ""),
            start_time=str(data.get("start_time") or "10:00"),
            end_time=str(data.get("end_time") or "12:00"),
            max_seats=int(data.get("max_seats", 0)),
            status=str(data.get("status") or "OPEN").upper(),
        )
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc), "code": "VALIDATION_ERROR"}), 400
    except LookupError as exc:
        return jsonify({"error": str(exc), "code": "NOT_FOUND"}), 404
    return jsonify(res), 201


@api_bp.route("/sessions/<int:session_id>", methods=["PATCH", "PUT"])
@roles_required("organizer")
def api_update_session(session_id: int):
    """Update session status, room, or seat capacity."""
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        max_seats = int(data.get("max_seats", 0))
        expected_version = int(data["version"]) if data.get("version") not in (None, "") else None
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid numeric values.", "code": "VALIDATION_ERROR"}), 400

    payload, status_code = update_session(
        actor=g.current_user,
        session_id=session_id,
        status=str(data.get("status") or "OPEN").upper(),
        max_seats=max_seats,
        room=data.get("room"),
        expected_version=expected_version,
    )
    return jsonify(payload), status_code


@api_bp.route("/audit", methods=["GET"])
@roles_required("organizer", "checker")
def api_audit():
    """Return server-filtered audit history entries."""
    result_filter = request.args.get("result", "").strip().upper() or None
    action_filter = request.args.get("action", "").strip().upper() or None
    q = request.args.get("q", "").strip()
    limit = request.args.get("limit", default=100, type=int)
    return jsonify({"entries": get_audit_entries(result_filter=result_filter, action_filter=action_filter, q=q, limit=limit)})
