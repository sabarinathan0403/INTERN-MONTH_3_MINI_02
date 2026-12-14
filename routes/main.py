"""Server-rendered HTML page routes for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import csv
import io

from flask import Blueprint, Response, flash, g, redirect, render_template, request, url_for

from security import login_required, roles_required, sanitize_csv_cell
from services import (
    create_event,
    create_session,
    get_audit_entries,
    get_live_summary,
    get_participant_codes,
    issue_participant_code,
    revoke_participant_code,
    update_session,
)

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    """Redirect authenticated users to their role workspace, otherwise login."""
    user = getattr(g, "current_user", None)
    if not user:
        return redirect(url_for("auth.login"))
    if user["role"] == "checker":
        return redirect(url_for("main.kiosk"))
    if user["role"] == "participant":
        return redirect(url_for("main.participant_portal"))
    return redirect(url_for("main.dashboard"))


@main_bp.route("/dashboard")
@login_required
def dashboard():
    """Live attendance dashboard with server-side filters and capacity metrics."""
    event_id = request.args.get("event_id", type=int)
    status = request.args.get("status", "").strip().upper() or None
    q = request.args.get("q", "").strip()
    summary = get_live_summary(event_id=event_id, status=status, q=q)
    return render_template(
        "dashboard.html",
        summary=summary,
        filter_event_id=event_id,
        filter_status=status or "",
        filter_q=q,
    )


@main_bp.route("/kiosk")
@roles_required("checker", "organizer")
def kiosk():
    """Volunteer checker & organizer live check-in kiosk."""
    summary = get_live_summary()
    open_sessions = [s for s in summary["sessions"] if s["status"] == "OPEN"]
    preselect_session_id = request.args.get("session_id", type=int)
    return render_template(
        "kiosk.html",
        summary=summary,
        open_sessions=open_sessions,
        all_sessions=summary["sessions"],
        preselect_session_id=preselect_session_id,
    )


@main_bp.route("/participant", methods=["GET", "POST"])
@roles_required("participant", "organizer")
def participant_portal():
    """Participant pass view: list open workshops and issue/refresh short-lived check-in tokens."""
    user = g.current_user
    if request.method == "POST":
        session_id = request.form.get("session_id", type=int)
        if not session_id:
            flash("Please select a valid workshop session.", "error")
        else:
            payload, status_code = issue_participant_code(
                actor=user,
                session_id=session_id,
                student_id=user["student_id"],
                student_alias=user["display_name"].replace(" (Participant)", ""),
                department=user["department"],
                user_id=user["id"],
            )
            if status_code >= 400:
                flash(payload.get("error", "Unable to issue token."), "error")
            else:
                flash(
                    f"Short-lived check-in token {payload['token']} issued for {payload['session_code']}.",
                    "success",
                )
        return redirect(url_for("main.participant_portal"))

    summary = get_live_summary()
    open_sessions = [s for s in summary["sessions"] if s["status"] != "CLOSED"]
    my_passes = get_participant_codes(user_id=user["id"]) if user["role"] == "participant" else get_participant_codes()
    return render_template(
        "participant.html",
        summary=summary,
        open_sessions=open_sessions,
        passes=my_passes,
    )


@main_bp.route("/organizer", methods=["GET", "POST"])
@roles_required("organizer")
def organizer_console():
    """Organizer administration: events, sessions, capacities, and token lifecycle."""
    user = g.current_user
    if request.method == "POST":
        action = request.form.get("form_action", "")
        try:
            if action == "create_event":
                res = create_event(
                    actor=user,
                    title=request.form.get("title", ""),
                    description=request.form.get("description", ""),
                    venue=request.form.get("venue", ""),
                )
                flash(f"Created event {res['event_code']}: {res['title']}", "success")
            elif action == "create_session":
                res = create_session(
                    actor=user,
                    event_id=request.form.get("event_id", type=int) or 0,
                    title=request.form.get("title", ""),
                    track=request.form.get("track", ""),
                    room=request.form.get("room", ""),
                    start_time=request.form.get("start_time", ""),
                    end_time=request.form.get("end_time", ""),
                    max_seats=request.form.get("max_seats", type=int) or 0,
                    status=request.form.get("status", "OPEN"),
                )
                flash(f"Created session {res['session_code']}: {res['title']}", "success")
            elif action == "update_session":
                payload, code = update_session(
                    actor=user,
                    session_id=request.form.get("session_id", type=int) or 0,
                    status=request.form.get("status", "OPEN"),
                    max_seats=request.form.get("max_seats", type=int) or 0,
                    room=request.form.get("room"),
                    expected_version=request.form.get("version", type=int),
                )
                flash(
                    f"Updated {payload['session_code']}." if code < 400 else payload.get("error", "Update failed."),
                    "success" if code < 400 else "error",
                )
            elif action == "issue_code":
                payload, code = issue_participant_code(
                    actor=user,
                    session_id=request.form.get("session_id", type=int) or 0,
                    student_id=request.form.get("student_id", ""),
                    student_alias=request.form.get("student_alias", ""),
                    department=request.form.get("department", "CSE"),
                    ttl_seconds=request.form.get("ttl_seconds", type=int),
                )
                flash(
                    f"Issued pass {payload['code']} (token: {payload['token']})."
                    if code < 400
                    else payload.get("error", "Issue failed."),
                    "success" if code < 400 else "error",
                )
            elif action == "revoke_code":
                payload, code = revoke_participant_code(
                    actor=user,
                    code_id=request.form.get("code_id", type=int) or 0,
                    reason=request.form.get("reason", "Revoked by organizer"),
                )
                flash(
                    f"Revoked participant pass {payload['code']}."
                    if code < 400
                    else payload.get("error", "Revoke failed."),
                    "success" if code < 400 else "error",
                )
            else:
                flash("Unsupported action submitted.", "error")
        except (ValueError, LookupError) as exc:
            flash(str(exc), "error")
        return redirect(url_for("main.organizer_console"))

    q = request.args.get("q", "").strip()
    session_filter = request.args.get("session_id", type=int)
    summary = get_live_summary()
    codes = get_participant_codes(session_id=session_filter, q=q)
    return render_template(
        "organizer.html",
        summary=summary,
        codes=codes,
        filter_q=q,
        filter_session_id=session_filter,
    )


@main_bp.route("/audit")
@roles_required("organizer", "checker")
def audit_history():
    """Server-side filtered audit history log."""
    result_filter = request.args.get("result", "").strip().upper() or None
    action_filter = request.args.get("action", "").strip().upper() or None
    q = request.args.get("q", "").strip()
    entries = get_audit_entries(result_filter=result_filter, action_filter=action_filter, q=q, limit=150)
    return render_template(
        "audit.html",
        entries=entries,
        filter_result=result_filter or "",
        filter_action=action_filter or "",
        filter_q=q,
    )


@main_bp.route("/audit/export")
@roles_required("organizer")
def export_audit_csv():
    """Export sanitized audit history CSV (organizer only, formula-injection protected)."""
    result_filter = request.args.get("result", "").strip().upper() or None
    action_filter = request.args.get("action", "").strip().upper() or None
    q = request.args.get("q", "").strip()
    entries = get_audit_entries(result_filter=result_filter, action_filter=action_filter, q=q, limit=500)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Audit Code", "Timestamp (UTC)", "Action", "Actor", "Role", "Target Type", "Target ID", "Old State", "New State", "Result", "Reason"])
    for row in entries:
        writer.writerow([
            sanitize_csv_cell(row["audit_code"]),
            sanitize_csv_cell(row["created_at"]),
            sanitize_csv_cell(row["action"]),
            sanitize_csv_cell(row["actor_username"]),
            sanitize_csv_cell(row["actor_role"]),
            sanitize_csv_cell(row["target_type"]),
            sanitize_csv_cell(row["target_id"]),
            sanitize_csv_cell(row["old_state"]),
            sanitize_csv_cell(row["new_state"]),
            sanitize_csv_cell(row["result"]),
            sanitize_csv_cell(row["reason"]),
        ])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=eventsync_audit_report.csv"},
    )
