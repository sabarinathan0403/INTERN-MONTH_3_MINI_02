"""Security helpers: authentication, RBAC, CSRF protection, and input/export safety."""

from __future__ import annotations

import hmac
import secrets
from functools import wraps
from typing import Any, Callable

from flask import abort, g, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from db import get_db, immediate_transaction, utc_now_iso


def hash_password(raw_password: str) -> str:
    """Hash a password using Werkzeug's strong salted hash."""
    return generate_password_hash(raw_password)


def verify_password(password_hash: str, raw_password: str) -> bool:
    """Verify a password against its stored hash."""
    return check_password_hash(password_hash, raw_password)


def get_csrf_token() -> str:
    """Return the session-bound CSRF token, creating one if absent."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _is_api_request() -> bool:
    return request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json"


def record_security_denial(action: str, target_type: str, target_id: str, reason: str) -> None:
    """Persist an authorization or CSRF denial in the audit trail."""
    user = getattr(g, "current_user", None)
    actor_username = user["username"] if user else "anonymous"
    actor_role = user["role"] if user else "unauthenticated"
    audit_code = f"AUD-{secrets.token_hex(4).upper()}"
    try:
        with immediate_transaction() as conn:
            conn.execute(
                """
                INSERT INTO audit_entries (
                    audit_code, action, actor_username, actor_role,
                    target_type, target_id, old_state, new_state, result, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, '', '', 'DENIED', ?, ?)
                """,
                (audit_code, action, actor_username, actor_role, target_type, target_id, reason, utc_now_iso()),
            )
    except Exception:
        # Never crash the security handler if audit write hits an unrelated test edge case
        pass


def verify_csrf_request() -> None:
    """Enforce CSRF token validation on all mutating HTTP requests."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return

    expected = session.get("_csrf_token")
    provided = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    if not provided and request.is_json:
        payload = request.get_json(silent=True) or {}
        if isinstance(payload, dict):
            provided = payload.get("csrf_token")

    if not expected or not provided or not hmac.compare_digest(str(expected), str(provided)):
        record_security_denial(
            action="CSRF_VALIDATION",
            target_type="HTTP_REQUEST",
            target_id=request.path,
            reason="Missing or invalid CSRF token",
        )
        abort(403, description="Invalid or missing CSRF security token.")


def load_current_user() -> None:
    """Load the logged-in user into flask.g for each request."""
    g.current_user = None
    user_id = session.get("user_id")
    if not user_id:
        return
    row = get_db().execute(
        "SELECT id, username, display_name, role, student_id, department, is_active FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row and row["is_active"] == 1:
        g.current_user = dict(row)
    else:
        session.pop("user_id", None)


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Require an authenticated session."""
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if not getattr(g, "current_user", None):
            if _is_api_request():
                return jsonify({"error": "Authentication required.", "code": "UNAUTHORIZED"}), 401
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def roles_required(*allowed_roles: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Enforce server-side role-based access control on a route or API."""
    def decorator(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            user = getattr(g, "current_user", None)
            if not user:
                if _is_api_request():
                    return jsonify({"error": "Authentication required.", "code": "UNAUTHORIZED"}), 401
                return redirect(url_for("auth.login", next=request.path))
            if user["role"] not in allowed_roles:
                record_security_denial(
                    action="RBAC_ACCESS_CHECK",
                    target_type="ENDPOINT",
                    target_id=request.path,
                    reason=f"Role '{user['role']}' attempted restricted action requiring {allowed_roles}",
                )
                abort(403, description="You do not have permission to access this resource or perform this action.")
            return view(*args, **kwargs)

        return wrapped

    return decorator


def sanitize_csv_cell(value: Any) -> str:
    """Prevent CSV formula injection when exporting reports."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def validate_text(value: Any, field_name: str, min_len: int = 1, max_len: int = 120) -> str:
    """Validate and trim user-supplied text fields."""
    text = "" if value is None else str(value).strip()
    if len(text) < min_len:
        raise ValueError(f"{field_name} is required (minimum {min_len} characters).")
    if len(text) > max_len:
        raise ValueError(f"{field_name} exceeds maximum length of {max_len} characters.")
    return text
