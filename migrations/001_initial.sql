-- EventSync - Live Workshop Check-In
-- Migration 001: Normalized relational schema with integrity constraints

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('organizer', 'checker', 'participant')),
    student_id TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT 'General',
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_code TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    venue TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'COMPLETED', 'CANCELLED')),
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    session_code TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    track TEXT NOT NULL DEFAULT 'Workshop',
    room TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'PAUSED', 'CLOSED')),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capacities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL UNIQUE REFERENCES sessions(id) ON DELETE CASCADE,
    max_seats INTEGER NOT NULL CHECK (max_seats > 0),
    checked_in_count INTEGER NOT NULL DEFAULT 0 CHECK (checked_in_count >= 0 AND checked_in_count <= max_seats),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS participant_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    token TEXT NOT NULL UNIQUE,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    student_id TEXT NOT NULL,
    student_alias TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT 'CSE',
    expires_at TEXT NOT NULL,
    is_revoked INTEGER NOT NULL DEFAULT 0 CHECK (is_revoked IN (0, 1)),
    revoked_reason TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checkin_code TEXT NOT NULL UNIQUE,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    participant_code_id INTEGER NOT NULL REFERENCES participant_codes(id) ON DELETE CASCADE,
    checked_in_by INTEGER NOT NULL REFERENCES users(id),
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'ACCEPTED' CHECK (status IN ('ACCEPTED')),
    kiosk_label TEXT NOT NULL DEFAULT 'Kiosk-Main',
    checked_in_at TEXT NOT NULL,
    UNIQUE (session_id, participant_code_id)
);

CREATE TABLE IF NOT EXISTS idempotency_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    action TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_code TEXT NOT NULL UNIQUE,
    action TEXT NOT NULL,
    actor_username TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    old_state TEXT NOT NULL DEFAULT '',
    new_state TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL CHECK (result IN ('ACCEPTED', 'REJECTED', 'DENIED', 'IDEMPOTENT_REPLAY')),
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_event_status ON sessions(event_id, status);
CREATE INDEX IF NOT EXISTS idx_participant_codes_session ON participant_codes(session_id);
CREATE INDEX IF NOT EXISTS idx_participant_codes_token ON participant_codes(token);
CREATE INDEX IF NOT EXISTS idx_checkins_session_time ON checkins(session_id, checked_in_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_entries_created ON audit_entries(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_entries_result ON audit_entries(result);
