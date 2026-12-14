"""Authentication routes for role-based EventSync entry."""

from __future__ import annotations

import secrets

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for

from db import get_db, immediate_transaction, utc_now_iso
from security import get_csrf_token, hash_password, login_required, validate_text, verify_password

auth_bp = Blueprint("auth", __name__)


def _role_home(role: str) -> str:
    if role == "checker":
        return url_for("main.kiosk")
    if role == "participant":
        return url_for("main.participant_portal")
    return url_for("main.dashboard")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Role-based login screen with password verification and CSRF protection."""
    if getattr(g, "current_user", None):
        return redirect(_role_home(g.current_user["role"]))

    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        selected_role = (request.form.get("role_hint") or "").strip()

        row = get_db().execute(
            "SELECT * FROM users WHERE (username = ? OR UPPER(student_id) = UPPER(?)) AND is_active = 1",
            (username, username),
        ).fetchone()

        if not row or not verify_password(row["password_hash"], password):
            error = "Invalid username or password. Please verify your credentials."
            with immediate_transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO audit_entries (
                        audit_code, action, actor_username, actor_role,
                        target_type, target_id, old_state, new_state, result, reason, created_at
                    ) VALUES (?, 'AUTH_LOGIN', ?, ?, 'SESSION', ?, '', '', 'REJECTED', ?, ?)
                    """,
                    (
                        f"AUD-{secrets.token_hex(4).upper()}",
                        username or "unknown",
                        selected_role or "unknown",
                        username or "unknown",
                        "Invalid credentials",
                        utc_now_iso(),
                    ),
                )
        elif selected_role and selected_role != row["role"]:
            error = f"Account '{username}' has role '{row['role']}', not '{selected_role}'."
        else:
            session.clear()
            session["user_id"] = row["id"]
            session["_csrf_token"] = secrets.token_urlsafe(32)
            with immediate_transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO audit_entries (
                        audit_code, action, actor_username, actor_role,
                        target_type, target_id, old_state, new_state, result, reason, created_at
                    ) VALUES (?, 'AUTH_LOGIN', ?, ?, 'USER', ?, 'LOGGED_OUT', 'LOGGED_IN', 'ACCEPTED', 'Authenticated session started', ?)
                    """,
                    (
                        f"AUD-{secrets.token_hex(4).upper()}",
                        row["username"],
                        row["role"],
                        row["username"],
                        utc_now_iso(),
                    ),
                )
            next_url = request.args.get("next") or request.form.get("next")
            if next_url and next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect(_role_home(row["role"]))

    get_csrf_token()
    show_demo_helpers = current_app.config.get("FLASK_ENV") != "production"
    return render_template("login.html", error=error, show_demo_helpers=show_demo_helpers)


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Lightweight synthetic participant self-registration (participant role only)."""
    if getattr(g, "current_user", None):
        return redirect(_role_home(g.current_user["role"]))

    error = None
    if request.method == "POST":
        try:
            display_name = validate_text(request.form.get("display_name"), "Display name", 2, 60)
            student_id = validate_text(request.form.get("student_id"), "Campus / Student ID", 3, 40).upper()
            username = validate_text(request.form.get("username"), "Username", 3, 40).lower()
            department = validate_text(request.form.get("department") or "CSE", "Department", 2, 40)
            password = request.form.get("password") or ""
            if len(password) < 8:
                raise ValueError("Password must be at least 8 characters long.")
            if not all(ch.isalnum() or ch in ("_", "-", ".") for ch in username):
                raise ValueError("Username may only contain letters, numbers, '.', '-', or '_'.")

            with immediate_transaction() as conn:
                dup = conn.execute(
                    "SELECT username, student_id FROM users WHERE username = ? OR UPPER(student_id) = ?",
                    (username, student_id),
                ).fetchone()
                if dup:
                    raise ValueError("An account with that username or Campus ID already exists.")

                cur = conn.execute(
                    """
                    INSERT INTO users (username, display_name, role, student_id, department, password_hash, is_active, created_at)
                    VALUES (?, ?, 'participant', ?, ?, ?, 1, ?)
                    """,
                    (username, f"{display_name} (Participant)", student_id, department, hash_password(password), utc_now_iso()),
                )
                new_user_id = cur.lastrowid
                conn.execute(
                    """
                    INSERT INTO audit_entries (
                        audit_code, action, actor_username, actor_role,
                        target_type, target_id, old_state, new_state, result, reason, created_at
                    ) VALUES (?, 'AUTH_REGISTER', ?, 'participant', 'USER', ?, 'NONE', 'PARTICIPANT_CREATED', 'ACCEPTED', 'Participant self-registered', ?)
                    """,
                    (f"AUD-{secrets.token_hex(4).upper()}", username, student_id, utc_now_iso()),
                )

            session.clear()
            session["user_id"] = new_user_id
            session["_csrf_token"] = secrets.token_urlsafe(32)
            flash(f"Welcome, {display_name}! Your participant pass profile is ready.", "success")
            return redirect(url_for("main.participant_portal"))
        except ValueError as exc:
            error = str(exc)

    get_csrf_token()
    return render_template("register.html", error=error)


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    """Sign out current user and clear session."""
    user = g.current_user
    with immediate_transaction() as conn:
        conn.execute(
            """
            INSERT INTO audit_entries (
                audit_code, action, actor_username, actor_role,
                target_type, target_id, old_state, new_state, result, reason, created_at
            ) VALUES (?, 'AUTH_LOGOUT', ?, ?, 'USER', ?, 'LOGGED_IN', 'LOGGED_OUT', 'ACCEPTED', 'User signed out', ?)
            """,
            (
                f"AUD-{secrets.token_hex(4).upper()}",
                user["username"],
                user["role"],
                user["username"],
                utc_now_iso(),
            ),
        )
    session.clear()
    flash("You have been signed out safely.", "info")
    return redirect(url_for("auth.login"))
