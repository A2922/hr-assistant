import sqlite3
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from app.auth import hash_password

DATA_DIR = Path(os.getenv("HR_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "hr.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    email TEXT,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('employee', 'manager', 'admin')),
    is_active INTEGER NOT NULL DEFAULT 1,
    auth_version INTEGER NOT NULL DEFAULT 0,
    manager_id INTEGER REFERENCES users(id),
    department_id INTEGER REFERENCES departments(id)
);
CREATE TABLE IF NOT EXISTS leave_balances (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    casual INTEGER NOT NULL,
    sick INTEGER NOT NULL,
    earned INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    subject TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'Other' CHECK (category IN (
        'Leave', 'Payroll', 'Benefits', 'Workplace policy', 'Other'
    )),
    priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN (
        'low', 'normal', 'high', 'urgent'
    )),
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS ticket_participants (
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    added_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ticket_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_ticket_participants_user
    ON ticket_participants(user_id, ticket_id);
CREATE TABLE IF NOT EXISTS ticket_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    message TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS chat_conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT 'New chat',
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_chat_conversations_user_updated
    ON chat_conversations(user_id, updated_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    conversation_id INTEGER REFERENCES chat_conversations(id) ON DELETE CASCADE,
    sender TEXT NOT NULL CHECK (sender IN ('user', 'assistant')),
    message TEXT NOT NULL,
    sources_json TEXT NOT NULL DEFAULT '[]',
    tools_json TEXT NOT NULL DEFAULT '[]',
    citations_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_user_created
    ON chat_messages(user_id, created_at, id);
CREATE TABLE IF NOT EXISTS policy_answer_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    question_hash TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    answer TEXT NOT NULL,
    sources_json TEXT NOT NULL DEFAULT '[]',
    citations_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, role, question_hash, policy_version)
);
CREATE TABLE IF NOT EXISTS password_reset_codes (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT UNIQUE NOT NULL,
    access TEXT NOT NULL CHECK (access IN ('employee', 'manager', 'everyone')),
    uploaded_by TEXT NOT NULL,
    chunks INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS leave_types (
    code TEXT PRIMARY KEY CHECK (code IN ('CASUAL', 'SICK', 'EARNED')),
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS leave_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES users(id),
    manager_id INTEGER REFERENCES users(id),
    leave_type TEXT REFERENCES leave_types(code),
    start_date TEXT,
    end_date TEXT,
    leave_days INTEGER,
    is_emergency INTEGER NOT NULL DEFAULT 0,
    certificate_required INTEGER NOT NULL DEFAULT 0,
    certificate_verified INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN (
        'DRAFT', 'VALIDATED', 'AWAITING_CONFIRMATION', 'SUBMITTED',
        'PENDING_APPROVAL', 'APPROVED', 'REJECTED', 'CANCELLED'
    )),
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_leave_requests_employee_status
    ON leave_requests(employee_id, status);
CREATE INDEX IF NOT EXISTS idx_leave_requests_manager_status
    ON leave_requests(manager_id, status);
CREATE TABLE IF NOT EXISTS leave_approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL UNIQUE REFERENCES leave_requests(id),
    manager_id INTEGER NOT NULL REFERENCES users(id),
    approver_user_id INTEGER REFERENCES users(id),
    decision TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    comments TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS conversation_sessions (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CLOSED')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_conversation_per_user
    ON conversation_sessions(user_id) WHERE status = 'ACTIVE';
CREATE TABLE IF NOT EXISTS workflow_states (
    session_id TEXT PRIMARY KEY REFERENCES conversation_sessions(id) ON DELETE CASCADE,
    intent TEXT NOT NULL,
    slots_json TEXT NOT NULL DEFAULT '{}',
    workflow_status TEXT NOT NULL,
    leave_request_id INTEGER REFERENCES leave_requests(id),
    last_prompt TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id INTEGER REFERENCES users(id),
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_entity
    ON audit_logs(entity_type, entity_id, id);
"""

# Demo accounts. Change these passwords before showing the project to anyone.
DEMO_USERS = [
    ("alice", "alice123", "employee", (7, 9, 14)),
    ("bob", "bob123", "manager", (10, 8, 20)),
    ("hr_admin", "admin123", "admin", (12, 10, 18)),
]


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    """Create tables and insert the demo users once."""
    with connect() as conn:
        conn.executescript(SCHEMA)
        document_schema = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'documents'"
        ).fetchone()["sql"]
        if "'everyone'" not in document_schema.lower():
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ALTER TABLE documents RENAME TO documents_legacy")
            conn.execute(
                "CREATE TABLE documents ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "filename TEXT UNIQUE NOT NULL, "
                "access TEXT NOT NULL CHECK (access IN ('employee', 'manager', 'everyone')), "
                "uploaded_by TEXT NOT NULL, "
                "chunks INTEGER NOT NULL, "
                "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute(
                "INSERT INTO documents (id, filename, access, uploaded_by, chunks, created_at) "
                "SELECT id, filename, access, uploaded_by, chunks, created_at "
                "FROM documents_legacy"
            )
            conn.execute("DROP TABLE documents_legacy")
        user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        ticket_columns = {row["name"] for row in conn.execute("PRAGMA table_info(tickets)")}
        chat_columns = {row["name"] for row in conn.execute("PRAGMA table_info(chat_messages)")}
        approval_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(leave_approvals)")
        }
        if "email" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN email TEXT")
        if "is_active" not in user_columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"
            )
        if "auth_version" not in user_columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 0"
            )
        if "manager_id" not in user_columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN manager_id INTEGER REFERENCES users(id)"
            )
        if "department_id" not in user_columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN department_id INTEGER REFERENCES departments(id)"
            )
        if "category" not in ticket_columns:
            conn.execute(
                "ALTER TABLE tickets ADD COLUMN category TEXT NOT NULL DEFAULT 'Other' "
                "CHECK (category IN ('Leave', 'Payroll', 'Benefits', 'Workplace policy', 'Other'))"
            )
        if "priority" not in ticket_columns:
            conn.execute(
                "ALTER TABLE tickets ADD COLUMN priority TEXT NOT NULL DEFAULT 'normal' "
                "CHECK (priority IN ('low', 'normal', 'high', 'urgent'))"
            )
        if "updated_at" not in ticket_columns:
            conn.execute("ALTER TABLE tickets ADD COLUMN updated_at TEXT")
            conn.execute("UPDATE tickets SET updated_at = created_at WHERE updated_at IS NULL")
        if "citations_json" not in chat_columns:
            conn.execute(
                "ALTER TABLE chat_messages ADD COLUMN citations_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "conversation_id" not in chat_columns:
            conn.execute(
                "ALTER TABLE chat_messages ADD COLUMN conversation_id INTEGER "
                "REFERENCES chat_conversations(id) ON DELETE CASCADE"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation "
            "ON chat_messages(conversation_id, id)"
        )
        if "approver_user_id" not in approval_columns:
            conn.execute(
                "ALTER TABLE leave_approvals ADD COLUMN approver_user_id INTEGER "
                "REFERENCES users(id)"
            )
        conn.execute(
            "UPDATE leave_approvals SET approver_user_id = manager_id "
            "WHERE approver_user_id IS NULL"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_unique "
            "ON users(email COLLATE NOCASE) WHERE email IS NOT NULL AND email != ''"
        )
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            for username, password, role, (casual, sick, earned) in DEMO_USERS:
                cur = conn.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                    (username, hash_password(password), role),
                )
                conn.execute(
                    "INSERT INTO leave_balances "
                    "(user_id, casual, sick, earned) VALUES (?, ?, ?, ?)",
                    (cur.lastrowid, casual, sick, earned),
                )
            conn.execute(
                "UPDATE users SET manager_id = (SELECT id FROM users WHERE username = 'bob') "
                "WHERE username = 'alice'"
            )
        conn.executemany(
            "INSERT OR IGNORE INTO leave_types (code, name) VALUES (?, ?)",
            (("CASUAL", "Casual Leave"), ("SICK", "Sick Leave"), ("EARNED", "Earned Leave")),
        )
        legacy_users = conn.execute(
            "SELECT DISTINCT user_id FROM chat_messages WHERE conversation_id IS NULL"
        ).fetchall()
        for legacy_user in legacy_users:
            user_id = legacy_user["user_id"]
            first_message = conn.execute(
                "SELECT message FROM chat_messages "
                "WHERE user_id = ? AND sender = 'user' ORDER BY id LIMIT 1",
                (user_id,),
            ).fetchone()
            title = _chat_title(first_message["message"]) if first_message else "Previous chat"
            timestamps = conn.execute(
                "SELECT MIN(created_at), MAX(created_at) FROM chat_messages "
                "WHERE user_id = ? AND conversation_id IS NULL",
                (user_id,),
            ).fetchone()
            cur = conn.execute(
                "INSERT INTO chat_conversations "
                "(user_id, title, status, created_at, updated_at) VALUES (?, ?, 'OPEN', ?, ?)",
                (user_id, title, timestamps[0], timestamps[1]),
            )
            conn.execute(
                "UPDATE chat_messages SET conversation_id = ? "
                "WHERE user_id = ? AND conversation_id IS NULL",
                (cur.lastrowid, user_id),
            )


def get_user_by_username(username: str):
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None


def get_user_by_id(user_id: int):
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def get_active_user_by_email(email: str):
    with connect() as conn:
        row = conn.execute(
            "SELECT id, username, email FROM users "
            "WHERE email = ? COLLATE NOCASE AND is_active = 1",
            (email.strip(),),
        ).fetchone()
        return dict(row) if row else None


def is_user_active(user_id: int) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT is_active FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        return bool(row and row["is_active"])


def get_user_auth_state(user_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT is_active, auth_version FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None


def get_leave_balance(user_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT casual, sick, earned FROM leave_balances WHERE user_id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None


def available_leave_balance(user_id: int, leave_type: str) -> int | None:
    column = {"CASUAL": "casual", "SICK": "sick", "EARNED": "earned"}.get(leave_type)
    if column is None:
        return None
    with connect() as conn:
        row = conn.execute(
            f"SELECT b.{column} - COALESCE(("
            "SELECT SUM(r.leave_days) FROM leave_requests r "
            "WHERE r.employee_id = b.user_id AND r.leave_type = ? "
            "AND r.status = 'PENDING_APPROVAL'), 0) AS available "
            "FROM leave_balances b WHERE b.user_id = ?",
            (leave_type, user_id),
        ).fetchone()
        return max(0, row["available"]) if row else None


def has_leave_overlap(
    employee_id: int, excluded_request_id: int, start_date: str, end_date: str
) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM leave_requests WHERE employee_id = ? AND id != ? "
            "AND status IN ('PENDING_APPROVAL', 'APPROVED') "
            "AND start_date <= ? AND end_date >= ? LIMIT 1",
            (employee_id, excluded_request_id, end_date, start_date),
        ).fetchone()
        return row is not None


def get_active_leave_workflow(user_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT s.id AS session_id, w.intent, w.slots_json, w.workflow_status, "
            "w.leave_request_id, w.last_prompt, r.status AS request_status, "
            "r.leave_type, r.start_date, r.end_date, r.leave_days, r.is_emergency, "
            "r.certificate_required "
            "FROM conversation_sessions s JOIN workflow_states w ON w.session_id = s.id "
            "LEFT JOIN leave_requests r ON r.id = w.leave_request_id "
            "WHERE s.user_id = ? AND s.status = 'ACTIVE'",
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        workflow = dict(row)
        workflow["slots"] = json.loads(workflow.pop("slots_json"))
        return workflow


def save_leave_workflow(
    user_id: int,
    slots: dict,
    workflow_status: str,
    last_prompt: str,
    leave_type: str | None,
    start_date: str | None,
    end_date: str | None,
    leave_days: int | None,
    is_emergency: bool,
    certificate_required: bool,
    request_status: str,
):
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        created_request = False
        session = conn.execute(
            "SELECT id FROM conversation_sessions WHERE user_id = ? AND status = 'ACTIVE'",
            (user_id,),
        ).fetchone()
        if session is None:
            session_id = uuid4().hex
            conn.execute(
                "INSERT INTO conversation_sessions (id, user_id, status) "
                "VALUES (?, ?, 'ACTIVE')",
                (session_id, user_id),
            )
            request_id = None
        else:
            session_id = session["id"]
            state = conn.execute(
                "SELECT leave_request_id FROM workflow_states WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            request_id = state["leave_request_id"] if state else None

        if request_id is None:
            cursor = conn.execute(
                "INSERT INTO leave_requests (employee_id, idempotency_key) VALUES (?, ?)",
                (user_id, session_id),
            )
            request_id = cursor.lastrowid
            created_request = True

        previous = conn.execute(
            "SELECT status FROM leave_requests WHERE id = ?", (request_id,)
        ).fetchone()
        conn.execute(
            "UPDATE leave_requests SET leave_type = ?, start_date = ?, end_date = ?, "
            "leave_days = ?, is_emergency = ?, certificate_required = ?, status = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND employee_id = ?",
            (
                leave_type,
                start_date,
                end_date,
                leave_days,
                int(is_emergency),
                int(certificate_required),
                request_status,
                request_id,
                user_id,
            ),
        )
        if previous is not None and previous["status"] != request_status:
            if (
                previous["status"] == "DRAFT"
                and request_status == "AWAITING_CONFIRMATION"
            ):
                for old_status, new_status in (
                    ("DRAFT", "VALIDATED"),
                    ("VALIDATED", "AWAITING_CONFIRMATION"),
                ):
                    _insert_audit(
                        conn, user_id, "leave_request", request_id, "status_changed",
                        {"from": old_status, "to": new_status},
                    )
            else:
                _insert_audit(
                    conn, user_id, "leave_request", request_id, "status_changed",
                    {"from": previous["status"], "to": request_status},
                )
        conn.execute(
            "INSERT INTO workflow_states "
            "(session_id, intent, slots_json, workflow_status, leave_request_id, last_prompt) "
            "VALUES (?, 'apply_leave', ?, ?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET slots_json=excluded.slots_json, "
            "workflow_status=excluded.workflow_status, leave_request_id=excluded.leave_request_id, "
            "last_prompt=excluded.last_prompt, updated_at=CURRENT_TIMESTAMP",
            (session_id, json.dumps(slots), workflow_status, request_id, last_prompt),
        )
        if created_request:
            _insert_audit(
                conn, user_id, "leave_request", request_id, "draft_created",
                {"status": "DRAFT"},
            )
        return session_id, request_id


def close_leave_workflow(session_id: str, user_id: int, final_status: str):
    with connect() as conn:
        row = conn.execute(
            "SELECT s.user_id, w.leave_request_id, r.status FROM conversation_sessions s "
            "JOIN workflow_states w ON w.session_id = s.id "
            "JOIN leave_requests r ON r.id = w.leave_request_id "
            "WHERE s.id = ?",
            (session_id,),
        ).fetchone()
        if row is None or row["user_id"] != user_id:
            return False
        if final_status == "CANCELLED" and row["status"] not in {
            "DRAFT", "VALIDATED", "AWAITING_CONFIRMATION"
        }:
            raise ValueError("Only an unsubmitted leave request can be cancelled.")
        if final_status == "CANCELLED":
            conn.execute(
                "UPDATE leave_requests SET status = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (final_status, row["leave_request_id"]),
            )
            _insert_audit(
                conn, user_id, "leave_request", row["leave_request_id"], "cancelled", {}
            )
        conn.execute(
            "UPDATE conversation_sessions SET status = 'CLOSED', updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (session_id,),
        )
        return True


def _insert_audit(conn, actor_user_id, entity_type, entity_id, action, details):
    conn.execute(
        "INSERT INTO audit_logs "
        "(actor_user_id, entity_type, entity_id, action, details_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (actor_user_id, entity_type, str(entity_id), action, json.dumps(details)),
    )


def submit_leave_request(request_id: int, employee_id: int, explicit_confirmation: bool):
    if not explicit_confirmation:
        raise PermissionError("Explicit confirmation is required to submit leave.")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        request = conn.execute(
            "SELECT * FROM leave_requests WHERE id = ? AND employee_id = ?",
            (request_id, employee_id),
        ).fetchone()
        if request is None:
            raise ValueError("Leave request not found.")
        if request["status"] in {"PENDING_APPROVAL", "APPROVED", "REJECTED"}:
            return dict(request)
        if request["status"] != "AWAITING_CONFIRMATION":
            raise ValueError("This leave request is not ready to submit.")
        employee = conn.execute(
            "SELECT manager_id FROM users "
            "WHERE id = ? AND role IN ('employee', 'manager') AND is_active = 1",
            (employee_id,),
        ).fetchone()
        if employee is None or employee["manager_id"] is None:
            raise ValueError("HR must assign a reporting manager before submission.")
        manager = conn.execute(
            "SELECT id FROM users WHERE id = ? AND role = 'manager' AND is_active = 1",
            (employee["manager_id"],),
        ).fetchone()
        if manager is None:
            raise ValueError("The assigned reporting manager is not active.")
        column = {"CASUAL": "casual", "SICK": "sick", "EARNED": "earned"}[
            request["leave_type"]
        ]
        balance = conn.execute(
            f"SELECT {column} FROM leave_balances WHERE user_id = ?", (employee_id,)
        ).fetchone()
        reserved = conn.execute(
            "SELECT COALESCE(SUM(leave_days), 0) FROM leave_requests "
            "WHERE employee_id = ? AND leave_type = ? AND status = 'PENDING_APPROVAL'",
            (employee_id, request["leave_type"]),
        ).fetchone()[0]
        if balance is None or balance[column] - reserved < request["leave_days"]:
            raise ValueError("The available leave balance changed. Please review your request.")
        overlap = conn.execute(
            "SELECT 1 FROM leave_requests WHERE employee_id = ? AND id != ? "
            "AND status IN ('PENDING_APPROVAL', 'APPROVED') "
            "AND start_date <= ? AND end_date >= ?",
            (employee_id, request_id, request["end_date"], request["start_date"]),
        ).fetchone()
        if overlap:
            raise ValueError("This date range overlaps another pending or approved leave.")

        conn.execute(
            "UPDATE leave_requests SET manager_id = ?, status = 'SUBMITTED', "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (employee["manager_id"], request_id),
        )
        _insert_audit(
            conn, employee_id, "leave_request", request_id, "submitted", {}
        )
        conn.execute(
            "UPDATE leave_requests SET status = 'PENDING_APPROVAL', "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (request_id,),
        )
        _insert_audit(
            conn, employee_id, "leave_request", request_id, "pending_approval",
            {"manager_id": employee["manager_id"]},
        )
        conn.execute(
            "UPDATE conversation_sessions SET status = 'CLOSED', updated_at = CURRENT_TIMESTAMP "
            "WHERE id = (SELECT session_id FROM workflow_states WHERE leave_request_id = ?)",
            (request_id,),
        )
        return dict(conn.execute(
            "SELECT * FROM leave_requests WHERE id = ?", (request_id,)
        ).fetchone())


def get_leave_request(request_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT r.*, e.username AS employee_username, m.username AS manager_username "
            "FROM leave_requests r JOIN users e ON e.id = r.employee_id "
            "LEFT JOIN users m ON m.id = r.manager_id WHERE r.id = ?",
            (request_id,),
        ).fetchone()
        return dict(row) if row else None


def get_employee_leave_request(request_id: int, employee_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT r.*, a.comments AS decision_comments FROM leave_requests r "
            "LEFT JOIN leave_approvals a ON a.request_id = r.id "
            "WHERE r.id = ? AND r.employee_id = ?",
            (request_id, employee_id),
        ).fetchone()
        return dict(row) if row else None


def list_leave_request_audit(request_id: int):
    with connect() as conn:
        rows = conn.execute(
            "SELECT a.action, a.details_json, a.created_at, a.actor_user_id, "
            "u.username AS actor_username "
            "FROM audit_logs a LEFT JOIN users u ON u.id = a.actor_user_id "
            "WHERE a.entity_type = 'leave_request' AND a.entity_id = ? "
            "ORDER BY a.id",
            (str(request_id),),
        ).fetchall()
        return [
            {
                **dict(row),
                "details": json.loads(row["details_json"]),
            }
            for row in rows
        ]


def list_employee_leave_requests(employee_id: int):
    with connect() as conn:
        rows = conn.execute(
            "SELECT r.id, r.leave_type, r.start_date, r.end_date, r.leave_days, r.status, "
            "r.is_emergency, r.certificate_required, r.certificate_verified, r.created_at, "
            "r.updated_at, m.username AS manager_username, "
            "a.comments AS decision_comments, approver.username AS approver_username "
            "FROM leave_requests r "
            "LEFT JOIN users m ON m.id = r.manager_id "
            "LEFT JOIN leave_approvals a ON a.request_id = r.id "
            "LEFT JOIN users approver ON approver.id = a.approver_user_id "
            "WHERE r.employee_id = ? AND r.status NOT IN ('DRAFT', 'CANCELLED') "
            "ORDER BY r.id DESC",
            (employee_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def list_manager_leave_requests(manager_id: int):
    with connect() as conn:
        rows = conn.execute(
            "SELECT r.id, r.employee_id, e.username AS employee_username, r.leave_type, "
            "r.start_date, r.end_date, r.leave_days, r.status, r.is_emergency, "
            "r.certificate_required, r.certificate_verified, r.created_at, "
            "m.username AS manager_username "
            "FROM leave_requests r JOIN users e ON e.id = r.employee_id "
            "LEFT JOIN users m ON m.id = r.manager_id "
            "WHERE r.manager_id = ? AND r.status = 'PENDING_APPROVAL' ORDER BY r.id",
            (manager_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def list_admin_leave_requests():
    with connect() as conn:
        rows = conn.execute(
            "SELECT r.id, r.employee_id, e.username AS employee_username, r.leave_type, "
            "r.start_date, r.end_date, r.leave_days, r.status, r.is_emergency, "
            "r.certificate_required, r.certificate_verified, r.created_at, "
            "m.username AS manager_username "
            "FROM leave_requests r JOIN users e ON e.id = r.employee_id "
            "LEFT JOIN users m ON m.id = r.manager_id "
            "WHERE r.status = 'PENDING_APPROVAL' ORDER BY r.id"
        ).fetchall()
        return [dict(row) for row in rows]


def list_all_leave_requests(manager_id: int | None = None):
    """Return submitted leave history; optionally restrict it to a manager's reports."""
    base_query = (
        "SELECT r.id, r.employee_id, e.username AS employee_username, r.leave_type, "
        "r.start_date, r.end_date, r.leave_days, r.status, r.is_emergency, "
        "r.certificate_required, r.certificate_verified, r.created_at, r.updated_at, "
        "m.username AS manager_username, "
        "approver.username AS approver_username, "
        "la.comments AS decision_comments, la.decided_at "
        "FROM leave_requests r "
        "JOIN users e ON e.id = r.employee_id "
        "LEFT JOIN users m ON m.id = r.manager_id "
        "LEFT JOIN leave_approvals la ON la.request_id = r.id "
        "LEFT JOIN users approver ON approver.id = la.approver_user_id "
        "WHERE r.status NOT IN ('DRAFT', 'CANCELLED') "
    )
    params = ()
    if manager_id is not None:
        base_query += "AND r.manager_id = ? "
        params = (manager_id,)
    base_query += "ORDER BY r.updated_at DESC, r.id DESC"
    with connect() as conn:
        return [dict(row) for row in conn.execute(base_query, params).fetchall()]


def decide_leave_request(
    request_id: int,
    approver_id: int,
    decision: str,
    comments: str = "",
    certificate_verified: bool = False,
):
    if decision not in {"APPROVED", "REJECTED"}:
        raise ValueError("Decision must be APPROVED or REJECTED.")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        request = conn.execute(
            "SELECT * FROM leave_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        if request is None:
            return None
        approver = conn.execute(
            "SELECT role, is_active FROM users WHERE id = ?", (approver_id,)
        ).fetchone()
        is_assigned_manager = (
            approver is not None
            and approver["role"] == "manager"
            and request["manager_id"] == approver_id
        )
        is_active_hr = (
            approver is not None
            and approver["role"] == "admin"
            and approver["is_active"]
        )
        if approver is None or not approver["is_active"] or not (
            is_assigned_manager or is_active_hr
        ):
            raise PermissionError(
                "Only the assigned active manager or active HR may decide this request."
            )
        if request["status"] == decision:
            return dict(request)
        if request["status"] != "PENDING_APPROVAL":
            raise ValueError("This leave request is no longer pending approval.")
        if decision == "APPROVED":
            if request["certificate_required"] and not certificate_verified:
                raise ValueError("Confirm that the required medical certificate was reviewed.")
            column = {"CASUAL": "casual", "SICK": "sick", "EARNED": "earned"}[
                request["leave_type"]
            ]
            updated = conn.execute(
                f"UPDATE leave_balances SET {column} = {column} - ? "
                f"WHERE user_id = ? AND {column} >= ?",
                (request["leave_days"], request["employee_id"], request["leave_days"]),
            )
            if updated.rowcount != 1:
                raise ValueError("The employee no longer has enough leave balance to approve this request.")
        conn.execute(
            "UPDATE leave_requests SET status = ?, certificate_verified = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (decision, int(certificate_verified), request_id),
        )
        conn.execute(
            "INSERT INTO leave_approvals "
            "(request_id, manager_id, approver_user_id, decision, comments) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                request_id,
                request["manager_id"] or approver_id,
                approver_id,
                decision,
                comments[:1000],
            ),
        )
        _insert_audit(
            conn, approver_id, "leave_request", request_id, decision.lower(),
            {"comments": comments[:1000], "certificate_verified": certificate_verified},
        )
        return dict(conn.execute(
            "SELECT * FROM leave_requests WHERE id = ?", (request_id,)
        ).fetchone())


def create_ticket(
    user_id: int,
    subject: str,
    details: str = "",
    category: str = "Other",
    priority: str = "normal",
) -> int:
    if category not in {"Leave", "Payroll", "Benefits", "Workplace policy", "Other"}:
        raise ValueError("Choose a valid ticket category.")
    if priority not in {"low", "normal", "high", "urgent"}:
        raise ValueError("Choose a valid ticket priority.")
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO tickets (user_id, subject, details, category, priority) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, subject, details, category, priority),
        )
        return cur.lastrowid


def list_documents(role: str):
    """Documents a role may see. Admin sees everything."""
    allowed = ("employee", "everyone") if role == "employee" else (
        "employee", "manager", "everyone"
    )
    marks = ",".join("?" for _ in allowed)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT filename, access, uploaded_by, chunks FROM documents "
            f"WHERE access IN ({marks}) ORDER BY filename",
            allowed,
        ).fetchall()
        return [dict(r) for r in rows]


def add_document_row(filename: str, access: str, uploaded_by: str, chunks: int):
    with connect() as conn:
        conn.execute(
            "INSERT INTO documents (filename, access, uploaded_by, chunks) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(filename) DO UPDATE SET access=excluded.access, "
            "uploaded_by=excluded.uploaded_by, chunks=excluded.chunks",
            (filename, access, uploaded_by, chunks),
        )


def list_tickets(user_id: int | None = None, role: str = "employee"):
    """HR sees all tickets; other users see tickets they own or are assigned."""
    query = (
        "SELECT t.id, t.user_id, u.username, t.subject, t.details, t.category, "
        "t.priority, t.status, t.created_at, t.updated_at, "
        "last_message.message AS last_message, last_user.username AS last_message_by, "
        "last_message.created_at AS last_message_at "
        "FROM tickets t JOIN users u ON u.id = t.user_id "
        "LEFT JOIN ticket_messages last_message ON last_message.id = "
        "(SELECT MAX(m.id) FROM ticket_messages m WHERE m.ticket_id = t.id) "
        "LEFT JOIN users last_user ON last_user.id = last_message.user_id"
    )
    params = ()
    if role != "admin":
        query += (
            " WHERE t.user_id = ? OR EXISTS ("
            "SELECT 1 FROM ticket_participants p "
            "WHERE p.ticket_id = t.id AND p.user_id = ?)"
        )
        params = (user_id, user_id)
    query += " ORDER BY COALESCE(last_message.created_at, t.updated_at, t.created_at) DESC, t.id DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_ticket(ticket_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT t.id, t.user_id, u.username, t.subject, t.details, t.category, "
            "t.priority, t.status, t.created_at, t.updated_at, "
            "last_message.message AS last_message, last_user.username AS last_message_by, "
            "last_message.created_at AS last_message_at FROM tickets t "
            "JOIN users u ON u.id = t.user_id "
            "LEFT JOIN ticket_messages last_message ON last_message.id = "
            "(SELECT MAX(m.id) FROM ticket_messages m WHERE m.ticket_id = t.id) "
            "LEFT JOIN users last_user ON last_user.id = last_message.user_id "
            "WHERE t.id = ?",
            (ticket_id,),
        ).fetchone()
        return dict(row) if row else None


def can_access_ticket(ticket_id: int, user_id: int, role: str) -> bool:
    if role == "admin":
        return get_ticket(ticket_id) is not None
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM tickets t WHERE t.id = ? AND (t.user_id = ? OR EXISTS ("
            "SELECT 1 FROM ticket_participants p "
            "WHERE p.ticket_id = t.id AND p.user_id = ?))",
            (ticket_id, user_id, user_id),
        ).fetchone()
        return row is not None


def ticket_participants(ticket_id: int):
    with connect() as conn:
        rows = conn.execute(
            "SELECT u.id, u.username, u.role FROM ticket_participants p "
            "JOIN users u ON u.id = p.user_id WHERE p.ticket_id = ? "
            "ORDER BY u.username COLLATE NOCASE",
            (ticket_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def add_ticket_participants(ticket_id: int, creator_id: int, usernames: list[str]):
    with connect() as conn:
        ticket = conn.execute(
            "SELECT user_id FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
        if ticket is None:
            return None
        if ticket["user_id"] != creator_id:
            raise PermissionError("Only the ticket creator can assign participants.")

        for username in dict.fromkeys(name.strip() for name in usernames if name.strip()):
            user = conn.execute(
                "SELECT id, username, role FROM users "
                "WHERE username = ? COLLATE NOCASE AND is_active = 1",
                (username,),
            ).fetchone()
            if user is None:
                raise ValueError(f"No active user named {username!r}.")
            if user["id"] == creator_id:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO ticket_participants (ticket_id, user_id, added_by) "
                "VALUES (?, ?, ?)",
                (ticket_id, user["id"], creator_id),
            )
    return ticket_participants(ticket_id)


def list_ticket_messages(ticket_id: int):
    with connect() as conn:
        rows = conn.execute(
            "SELECT m.id, m.message, m.created_at, m.user_id, u.username, u.role "
            "FROM ticket_messages m JOIN users u ON u.id = m.user_id "
            "WHERE m.ticket_id = ? ORDER BY m.id",
            (ticket_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def add_ticket_message(ticket_id: int, user_id: int, message: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO ticket_messages (ticket_id, user_id, message) VALUES (?, ?, ?)",
            (ticket_id, user_id, message),
        )
        conn.execute(
            "UPDATE tickets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (ticket_id,),
        )
        return cur.lastrowid


def add_chat_message(
    user_id: int,
    sender: str,
    message: str,
    sources: list[str] | None = None,
    tools_used: list[str] | None = None,
    citations: list[dict] | None = None,
    conversation_id: int | None = None,
) -> int:
    if sender not in ("user", "assistant"):
        raise ValueError("sender must be 'user' or 'assistant'")
    if conversation_id is None:
        conversation = get_or_create_active_chat(user_id)
        conversation_id = conversation["id"]
    with connect() as conn:
        conversation = conn.execute(
            "SELECT title FROM chat_conversations "
            "WHERE id = ? AND user_id = ? AND status = 'OPEN'",
            (conversation_id, user_id),
        ).fetchone()
        if conversation is None:
            raise ValueError("Chat was not found or is closed.")
        cur = conn.execute(
            "INSERT INTO chat_messages "
            "(user_id, conversation_id, sender, message, sources_json, tools_json, citations_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                conversation_id,
                sender,
                message,
                json.dumps(sources or []),
                json.dumps(tools_used or []),
                json.dumps(citations or []),
            ),
        )
        if sender == "user" and conversation["title"] == "New chat":
            conn.execute(
                "UPDATE chat_conversations SET title = ? "
                "WHERE id = ? AND user_id = ? AND title = 'New chat'",
                (_chat_title(message), conversation_id, user_id),
            )
        conn.execute(
            "UPDATE chat_conversations SET updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?",
            (conversation_id, user_id),
        )
        return cur.lastrowid


def _chat_title(message: str) -> str:
    title = " ".join(message.split())
    return title if len(title) <= 56 else title[:53].rstrip() + "..."


def create_chat_conversation(user_id: int):
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO chat_conversations (user_id) VALUES (?)",
            (user_id,),
        )
        row = conn.execute(
            "SELECT id, user_id, title, status, created_at, updated_at "
            "FROM chat_conversations WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


def get_or_create_active_chat(user_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT id, user_id, title, status, created_at, updated_at "
            "FROM chat_conversations WHERE user_id = ? AND status = 'OPEN' "
            "ORDER BY updated_at DESC, id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
    return dict(row) if row else create_chat_conversation(user_id)


def list_chat_conversations(user_id: int):
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, title, status, created_at, updated_at "
            "FROM chat_conversations WHERE user_id = ? "
            "ORDER BY updated_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_chat_conversation(user_id: int, conversation_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT id, user_id, title, status, created_at, updated_at "
            "FROM chat_conversations WHERE id = ? AND user_id = ?",
            (conversation_id, user_id),
        ).fetchone()
    return dict(row) if row else None


def update_chat_status(user_id: int, conversation_id: int, status: str) -> bool:
    if status not in ("OPEN", "CLOSED"):
        raise ValueError("status must be OPEN or CLOSED")
    with connect() as conn:
        cur = conn.execute(
            "UPDATE chat_conversations SET status = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?",
            (status, conversation_id, user_id),
        )
    return cur.rowcount > 0


def list_chat_messages(
    user_id: int,
    limit: int = 100,
    conversation_id: int | None = None,
):
    query = (
        "SELECT id, sender, message, sources_json, tools_json, citations_json, created_at "
        "FROM chat_messages WHERE user_id = ?"
    )
    params: list[int] = [user_id]
    if conversation_id is not None:
        query += " AND conversation_id = ?"
        params.append(conversation_id)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    messages = [dict(row) for row in reversed(rows)]
    for message in messages:
        message["sources"] = json.loads(message.pop("sources_json"))
        message["tools_used"] = json.loads(message.pop("tools_json"))
        message["citations"] = json.loads(message.pop("citations_json"))
    return messages


def get_cached_policy_answer(
    user_id: int,
    role: str,
    question_hash: str,
    policy_version: str,
):
    with connect() as conn:
        row = conn.execute(
            "SELECT answer, sources_json, citations_json FROM policy_answer_cache "
            "WHERE user_id = ? AND role = ? AND question_hash = ? AND policy_version = ?",
            (user_id, role, question_hash, policy_version),
        ).fetchone()
    if row is None:
        return None
    return {
        "answer": row["answer"],
        "sources": json.loads(row["sources_json"]),
        "citations": json.loads(row["citations_json"]),
    }


def cache_policy_answer(
    user_id: int,
    role: str,
    question_hash: str,
    policy_version: str,
    answer: str,
    sources: list[str],
    citations: list[dict],
):
    with connect() as conn:
        conn.execute(
            "DELETE FROM policy_answer_cache WHERE policy_version != ?",
            (policy_version,),
        )
        conn.execute(
            "INSERT INTO policy_answer_cache "
            "(user_id, role, question_hash, policy_version, answer, sources_json, citations_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, role, question_hash, policy_version) DO UPDATE SET "
            "answer = excluded.answer, sources_json = excluded.sources_json, "
            "citations_json = excluded.citations_json, created_at = CURRENT_TIMESTAMP",
            (
                user_id,
                role,
                question_hash,
                policy_version,
                answer,
                json.dumps(sources),
                json.dumps(citations),
            ),
        )
        conn.execute(
            "DELETE FROM policy_answer_cache WHERE user_id = ? AND id NOT IN "
            "(SELECT id FROM policy_answer_cache WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 100)",
            (user_id, user_id),
        )


def update_ticket_status(ticket_id: int, status: str, user_id: int, role: str) -> bool:
    if status not in {"in_progress", "resolved"}:
        raise ValueError("Tickets can only be moved to in progress or resolved.")
    with connect() as conn:
        ticket = conn.execute(
            "SELECT user_id, status FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
        if ticket is None:
            return False
        if status == "in_progress":
            assigned = conn.execute(
                "SELECT 1 FROM ticket_participants WHERE ticket_id = ? AND user_id = ?",
                (ticket_id, user_id),
            ).fetchone()
            if role != "admin" and not (
                role == "manager" and (assigned or ticket["user_id"] == user_id)
            ):
                raise PermissionError(
                    "Only HR or an assigned manager can start work on this ticket."
                )
            if ticket["status"] != "open":
                raise ValueError("Only open tickets can be moved to in progress.")
        elif status == "resolved":
            if ticket["user_id"] != user_id:
                raise PermissionError("Only the ticket creator can resolve it.")
            if ticket["status"] != "in_progress":
                raise ValueError("Only in-progress tickets can be resolved.")
        conn.execute(
            "UPDATE tickets SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, ticket_id),
        )
        return True


def update_ticket_priority(ticket_id: int, priority: str) -> bool:
    if priority not in {"low", "normal", "high", "urgent"}:
        raise ValueError("Choose a valid ticket priority.")
    with connect() as conn:
        result = conn.execute(
            "UPDATE tickets SET priority = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (priority, ticket_id),
        )
        return result.rowcount == 1


def store_password_reset_code(user_id: int, code_hash: str, now: float, ttl: int) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT created_at FROM password_reset_codes WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is not None and now - row["created_at"] < 60:
            return False
        conn.execute(
            "INSERT INTO password_reset_codes (user_id, code_hash, created_at, expires_at, attempts) "
            "VALUES (?, ?, ?, ?, 0) ON CONFLICT(user_id) DO UPDATE SET "
            "code_hash=excluded.code_hash, created_at=excluded.created_at, "
            "expires_at=excluded.expires_at, attempts=0",
            (user_id, code_hash, now, now + ttl),
        )
        return True


def consume_password_reset_code(
    user_id: int, code_hash: str, new_password_hash: str, now: float
) -> bool:
    import hmac

    with connect() as conn:
        user = conn.execute(
            "SELECT id FROM users WHERE id = ? AND is_active = 1",
            (user_id,),
        ).fetchone()
        if user is None:
            return False
        reset = conn.execute(
            "SELECT code_hash, expires_at, attempts FROM password_reset_codes "
            "WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if reset is None:
            return False
        if reset["expires_at"] <= now or reset["attempts"] >= 5:
            conn.execute(
                "DELETE FROM password_reset_codes WHERE user_id = ?", (user_id,)
            )
            return False
        if not hmac.compare_digest(reset["code_hash"], code_hash):
            conn.execute(
                "UPDATE password_reset_codes SET attempts = attempts + 1 WHERE user_id = ?",
                (user_id,),
            )
            return False
        conn.execute(
            "UPDATE users SET password_hash = ?, auth_version = auth_version + 1 WHERE id = ?",
            (new_password_hash, user_id),
        )
        conn.execute(
            "DELETE FROM password_reset_codes WHERE user_id = ?", (user_id,)
        )
        return True


def delete_password_reset_code(user_id: int):
    with connect() as conn:
        conn.execute("DELETE FROM password_reset_codes WHERE user_id = ?", (user_id,))


def update_password(user_id: int, password_hash: str) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE users SET password_hash = ?, auth_version = auth_version + 1 "
            "WHERE id = ? AND is_active = 1",
            (password_hash, user_id),
        )
        conn.execute(
            "DELETE FROM password_reset_codes WHERE user_id = ?", (user_id,)
        )
        return cur.rowcount > 0


def list_users():
    with connect() as conn:
        rows = conn.execute(
            "SELECT u.id, u.username, u.email, u.role, u.is_active, u.manager_id, "
            "m.username AS manager_username, u.department_id, d.name AS department_name "
            "FROM users u "
            "LEFT JOIN users m ON m.id = u.manager_id "
            "LEFT JOIN departments d ON d.id = u.department_id ORDER BY u.id"
        ).fetchall()
        return [dict(r) for r in rows]


def list_departments():
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, name FROM departments ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [dict(row) for row in rows]


def create_department(name: str):
    name = name.strip()
    if not name:
        raise ValueError("Department name cannot be blank.")
    try:
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO departments (name) VALUES (?)", (name.strip(),)
            )
            return cur.lastrowid
    except sqlite3.IntegrityError as exc:
        raise ValueError("A department with that name already exists.") from exc


def set_user_department(
    employee_id: int, department_id: int | None, actor_user_id: int | None = None
):
    with connect() as conn:
        employee = conn.execute(
            "SELECT role, department_id FROM users WHERE id = ?", (employee_id,)
        ).fetchone()
        if employee is None:
            return False
        if employee["role"] not in {"employee", "manager"}:
            raise ValueError("A department can only be assigned to an employee or manager.")
        if department_id is not None and conn.execute(
            "SELECT 1 FROM departments WHERE id = ?", (department_id,)
        ).fetchone() is None:
            raise ValueError("Choose an existing department.")
        if employee["department_id"] != department_id:
            conn.execute(
                "UPDATE users SET department_id = ? WHERE id = ?",
                (department_id, employee_id),
            )
            _insert_audit(
                conn, actor_user_id, "employee", employee_id, "department_changed",
                {"from": employee["department_id"], "to": department_id},
            )
        return True


def set_reporting_manager(
    employee_id: int, manager_id: int | None, actor_user_id: int | None = None
):
    with connect() as conn:
        employee = conn.execute(
            "SELECT role, manager_id FROM users WHERE id = ?", (employee_id,)
        ).fetchone()
        if employee is None:
            return False
        if employee["role"] not in {"employee", "manager"}:
            raise ValueError("A reporting manager can only be assigned to an employee or manager.")
        if manager_id is not None:
            manager = conn.execute(
                "SELECT role, is_active FROM users WHERE id = ?", (manager_id,)
            ).fetchone()
            if (
                manager is None or manager["role"] != "manager"
                or not manager["is_active"] or manager_id == employee_id
            ):
                raise ValueError("Choose an active manager account.")
        if employee["manager_id"] != manager_id:
            previous_manager_id = employee["manager_id"]
            conn.execute(
                "UPDATE users SET manager_id = ? WHERE id = ?",
                (manager_id, employee_id),
            )
            _insert_audit(
                conn, actor_user_id, "employee", employee_id, "reporting_manager_changed",
                {"from": previous_manager_id, "to": manager_id},
            )
            pending = conn.execute(
                "SELECT id FROM leave_requests WHERE employee_id = ? "
                "AND status = 'PENDING_APPROVAL'",
                (employee_id,),
            ).fetchall()
            conn.execute(
                "UPDATE leave_requests SET manager_id = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE employee_id = ? AND status = 'PENDING_APPROVAL'",
                (manager_id, employee_id),
            )
            for request in pending:
                _insert_audit(
                    conn, actor_user_id, "leave_request", request["id"], "manager_reassigned",
                    {"from": previous_manager_id, "to": manager_id},
                )
        return True


def create_user(username: str, email: str, password: str, role: str) -> int:
    """Create a user with default leave balances; usernames and emails are unique."""
    try:
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, ?)",
                (username, email.strip(), hash_password(password), role),
            )
            conn.execute(
                "INSERT INTO leave_balances "
                "(user_id, casual, sick, earned) VALUES (?, 12, 10, 18)",
                (cur.lastrowid,),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError as exc:
        raise ValueError("That username or email already exists") from exc


def set_user_email(user_id: int, email: str):
    try:
        with connect() as conn:
            cur = conn.execute(
                "UPDATE users SET email = ? WHERE id = ?",
                (email.strip(), user_id),
            )
            conn.execute(
                "DELETE FROM password_reset_codes WHERE user_id = ?", (user_id,)
            )
            return cur.rowcount > 0
    except sqlite3.IntegrityError as exc:
        raise ValueError("That email is already in use") from exc


def set_user_active(user_id: int, is_active: bool, actor_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT role, is_active FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return False
        if not is_active and user_id == actor_id:
            raise ValueError("You cannot deactivate your own account.")
        if not is_active and row["role"] == "admin":
            admins = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()[0]
            if admins <= 1:
                raise ValueError("The last active HR account cannot be deactivated.")
        if bool(row["is_active"]) != is_active:
            conn.execute(
                "UPDATE users SET is_active = ?, auth_version = auth_version + 1 "
                "WHERE id = ?",
                (int(is_active), user_id),
            )
            if not is_active and row["role"] == "manager":
                reports = conn.execute(
                    "SELECT id FROM users WHERE manager_id = ?", (user_id,)
                ).fetchall()
                conn.execute(
                    "UPDATE users SET manager_id = NULL WHERE manager_id = ?",
                    (user_id,),
                )
                requests = conn.execute(
                    "SELECT id FROM leave_requests WHERE manager_id = ? "
                    "AND status = 'PENDING_APPROVAL'",
                    (user_id,),
                ).fetchall()
                conn.execute(
                    "UPDATE leave_requests SET manager_id = NULL, "
                    "updated_at = CURRENT_TIMESTAMP WHERE manager_id = ? "
                    "AND status = 'PENDING_APPROVAL'",
                    (user_id,),
                )
                for report in reports:
                    _insert_audit(
                        conn, actor_id, "employee", report["id"],
                        "reporting_manager_deactivated", {"manager_id": user_id},
                    )
                for request in requests:
                    _insert_audit(
                        conn, actor_id, "leave_request", request["id"],
                        "manager_reassigned", {"from": user_id, "to": None},
                    )
        if not is_active:
            conn.execute(
                "DELETE FROM password_reset_codes WHERE user_id = ?", (user_id,)
            )
        return True


def sync_documents():
    """Register files already in data/policies (the sample ones) in the documents table."""
    from app.loader import chunk_text, load_documents

    with connect() as conn:
        known = {r["filename"] for r in conn.execute("SELECT filename FROM documents")}
    for doc in load_documents():
        if doc["source"] not in known:
            add_document_row(doc["source"], doc["access"], "seed data", len(chunk_text(doc["text"])))
