# EventSync - Live Workshop Check-In

**Framework:** Flask (Python 3.11+) · **Specification:** Cybernaut SRS 03  
**Design Theme:** Royal Lavender (`#241532`), Deep Black (`#100D12`), Champagne Gold (`#D4AF72`), Pure White (`#FFFFFF`), Soft Lavender (`#EAE2F1`)

---

## 1. Overview & Architecture Justification

**EventSync - Live Workshop Check-In** is a multi-user, real-time workshop registration and check-in portal built on **Flask** and **SQLite (WAL mode + `BEGIN IMMEDIATE` atomic transactions)** with **Server-Sent Events (SSE)** and automatic polling fallback.

Why **Flask** for EventSync:
- **Lightweight Real-Time Streaming:** Flask's `stream_with_context` serves low-latency SSE (`/api/stream/live`) without external message brokers, keeping deployment reproducible on any clean environment.
- **Explicit Transaction Control:** Direct SQLite transaction boundaries (`BEGIN IMMEDIATE`) combined with relational `UNIQUE(session_id, participant_code_id)` and `CHECK(checked_in_count <= max_seats)` constraints guarantee **0 double-counted check-ins** under concurrent multi-kiosk load.
- **Strict Security & RBAC:** Session-bound CSRF tokens, Werkzeug salted password hashing, and server-side `@roles_required` guards prevent direct URL/API bypasses.

---

## 2. Clean Environment Setup & Run Instructions

### Prerequisites
- Python 3.11+ (tested on Python 3.13)
- VS Code (optional; `.vscode/launch.json` included)

### Step-by-Step Setup
```bash
# 1. Open the eventsync folder
cd eventsync

# 2. Create and activate a virtual environment
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment variables (no secrets committed)
copy .env.example .env   # (or `cp .env.example .env` on macOS/Linux)

# 5. Apply SQL migrations & load reproducible synthetic seed data
python seed.py --reset

# 6. Start the Flask server
python app.py
```

Open **http://127.0.0.1:5000** in two browser windows to verify live two-browser updates.

---

## 3. Seeded Synthetic Demo Accounts

| Role | Username | Default Seed Password (`.env.example`) | Capabilities |
| :--- | :--- | :--- | :--- |
| **Event Organizer** | `organizer_lead` | `Organizer@EventSync2026` | Events, sessions, capacities, token issue/revoke, audit & CSV export |
| **Volunteer Checker (Kiosk 1)** | `checker_kiosk1` | `Checker@EventSync2026` | Live check-in kiosk, token validation, view audit & live counts |
| **Volunteer Checker (Kiosk 2)** | `checker_kiosk2` | `Checker@EventSync2026` | Concurrent second kiosk for two-browser race-condition demo |
| **Participant** | `participant_01` | `Participant@EventSync2026` | View open sessions, generate/refresh own short-lived check-in token |

### Pre-Seeded Test Tokens (for QA & Mentor Gates)
- `TKN-LIVE01` (`EVS-1001`) — Valid active token for `SES-001`
- `TKN-LIVE02` (`EVS-1002`) — Valid active token for `SES-001` (ideal for concurrent two-kiosk test)
- `TKN-CAP001` (`EVS-1003`) — Last remaining seat (`1/2`) for `SES-002`
- `TKN-EXP20S` (`EVS-EXP20`) — Pre-seeded token expired 20 seconds ago (`410 EXPIRED_CODE`)
- `TKN-REVOKED` (`EVS-REV01`) — Revoked participant pass (`403 REVOKED_CODE`)

---

## 4. Running Automated Tests

```bash
python -m unittest discover -s tests -v
```

Tests cover:
1. Valid check-in and capacity reconciliation (`stored_unique_checkins == total_checked_in`)
2. Expired token rejection (`EXPIRED_CODE`)
3. Double scan prevention & idempotent retry replay (`IDEMPOTENT_REPLAY` vs `409 DUPLICATE_CHECKIN`)
4. Invalid, closed, and mismatched session rejection + revoked code rejection
5. Maximum seat capacity enforcement (`409 CAPACITY_FULL`)
6. Multi-threaded two-kiosk concurrent check-in race test (`threading.Barrier(2)` -> strictly 1 accepted, 1 conflict)
7. RBAC enforcement, direct URL/API bypass blocks, and CSRF validation (`403 Forbidden`)
8. Optimistic version lock (`409 VERSION_CONFLICT`) and server-side search/filters

---

## 5. Project Structure

```text
eventsync/
├── app.py                   # Flask application factory & error handlers
├── config.py                # Environment-driven configuration
├── db.py                    # SQLite WAL connection, migration runner, BEGIN IMMEDIATE
├── security.py              # Password hashing, CSRF protection, RBAC, CSV sanitization
├── services.py              # Atomic check-in, idempotency, token TTL, audit logging
├── seed.py                  # Synthetic seed data & reset CLI
├── migrations/001_initial.sql
├── routes/
│   ├── auth.py              # Login / Logout
│   ├── main.py              # Dashboard, Kiosk, Participant, Organizer, Audit HTML views
│   └── api.py               # JSON APIs + SSE /api/stream/live
├── templates/               # Royal Lavender & Champagne Gold Jinja2 templates
├── static/                  # royal.css & eventsync.js
├── tests/test_eventsync.py  # Automated unittest suite
└── docs/FINAL_REPORT.md     # Complete SRS 03 report & Viva guide
```
