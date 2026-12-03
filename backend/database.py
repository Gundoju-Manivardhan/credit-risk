"""MySQL database integration and thread-safe fallbacks for CreditRisk-X."""
import atexit
from collections import deque
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional

import pymysql
from pymysql.cursors import DictCursor

import config

logger = logging.getLogger("creditrisk_x.database")

_lock = threading.RLock()
_client: Optional[pymysql.connections.Connection] = None
_schema_initialized: bool = False


def _column_exists(cur: Any, db_name: str, table_name: str, column_name: str) -> bool:
    cur.execute(
        """
        SELECT 1
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND COLUMN_NAME = %s
        LIMIT 1
        """,
        (db_name, table_name, column_name),
    )
    return cur.fetchone() is not None


def _index_exists(cur: Any, db_name: str, table_name: str, index_name: str) -> bool:
    cur.execute(
        """
        SELECT 1
        FROM INFORMATION_SCHEMA.STATISTICS
        WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND INDEX_NAME = %s
        LIMIT 1
        """,
        (db_name, table_name, index_name),
    )
    return cur.fetchone() is not None


def _ensure_schema(conn: pymysql.connections.Connection) -> None:
    """Create the target database, tables, migrations, and RLS views if needed."""
    global _schema_initialized
    with _lock:
        if _schema_initialized:
            return

        db_name = config.DATABASE_NAME.replace("`", "")
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        conn.select_db(db_name)

        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS predictions (
                    id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    model_version VARCHAR(128) NULL,
                    default_probability DOUBLE NULL,
                    band VARCHAR(32) NULL,
                    decision VARCHAR(128) NULL,
                    payload JSON NOT NULL,
                    created_at DATETIME(6) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id VARCHAR(64) PRIMARY KEY,
                    name VARCHAR(120) NOT NULL,
                    email VARCHAR(255) NOT NULL UNIQUE,
                    password_hash VARCHAR(255) NOT NULL,
                    role VARCHAR(32) NOT NULL DEFAULT 'customer',
                    email_verified TINYINT(1) NOT NULL DEFAULT 0,
                    verified_at DATETIME(6) NULL,
                    onboarding_completed TINYINT(1) NOT NULL DEFAULT 0,
                    created_at DATETIME(6) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    application_id VARCHAR(64) PRIMARY KEY,
                    user_id VARCHAR(64) NULL,
                    customer_email VARCHAR(255) NOT NULL,
                    customer_name VARCHAR(120) NOT NULL,
                    status VARCHAR(64) NOT NULL,
                    risk_classification VARCHAR(32) NOT NULL,
                    flagged TINYINT(1) NOT NULL DEFAULT 0,
                    default_probability DOUBLE NULL,
                    missing_documents JSON NOT NULL,
                    final_decision VARCHAR(64) NULL,
                    notes TEXT NULL,
                    created_at DATETIME(6) NOT NULL,
                    updated_at DATETIME(6) NOT NULL,
                    INDEX idx_applications_email (customer_email),
                    INDEX idx_applications_user_id (user_id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS email_logs (
                    id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    idempotency_key VARCHAR(255) NULL,
                    success TINYINT(1) NOT NULL DEFAULT 0,
                    payload JSON NOT NULL,
                    created_at DATETIME(6) NOT NULL,
                    INDEX idx_email_logs_idem (idempotency_key, success)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS bulk_batches (
                    id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    batch_id VARCHAR(64) NOT NULL,
                    source_name VARCHAR(255) NOT NULL,
                    total_count INT NOT NULL,
                    records_json LONGTEXT NOT NULL,
                    created_at DATETIME(6) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS auth_tokens (
                    id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    token_hash VARCHAR(64) NOT NULL,
                    user_id VARCHAR(64) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    purpose VARCHAR(32) NOT NULL,
                    expires_at DATETIME(6) NOT NULL,
                    used_at DATETIME(6) NULL,
                    created_at DATETIME(6) NOT NULL,
                    INDEX idx_auth_tokens_lookup (email, purpose, token_hash)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS revoked_tokens (
                    jti VARCHAR(64) PRIMARY KEY,
                    expires_at BIGINT NOT NULL,
                    created_at DATETIME(6) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS analytics_events (
                    id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    event_name VARCHAR(64) NOT NULL,
                    view_name VARCHAR(64) NULL,
                    session_id VARCHAR(64) NULL,
                    user_role VARCHAR(32) NULL,
                    properties JSON NOT NULL,
                    created_at DATETIME(6) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS error_events (
                    id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    error_id VARCHAR(32) NOT NULL,
                    source VARCHAR(32) NOT NULL,
                    path VARCHAR(255) NULL,
                    error_type VARCHAR(128) NOT NULL,
                    message VARCHAR(512) NOT NULL,
                    status_code INT NULL,
                    created_at DATETIME(6) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )

            # MySQL 8.0-safe incremental migrations for existing tables
            if not _column_exists(cur, db_name, "users", "email_verified"):
                cur.execute(
                    "ALTER TABLE users ADD COLUMN email_verified TINYINT(1) NOT NULL DEFAULT 0"
                )
            if not _column_exists(cur, db_name, "users", "verified_at"):
                cur.execute(
                    "ALTER TABLE users ADD COLUMN verified_at DATETIME(6) NULL"
                )
            if not _column_exists(cur, db_name, "users", "onboarding_completed"):
                cur.execute(
                    "ALTER TABLE users ADD COLUMN onboarding_completed TINYINT(1) NOT NULL DEFAULT 0"
                )
            if not _column_exists(cur, db_name, "applications", "user_id"):
                cur.execute(
                    "ALTER TABLE applications ADD COLUMN user_id VARCHAR(64) NULL"
                )
            if not _index_exists(cur, db_name, "applications", "idx_applications_user_id"):
                cur.execute(
                    "ALTER TABLE applications ADD INDEX idx_applications_user_id (user_id)"
                )

        try:
            import security
            security.ensure_rls_views(conn)
        except Exception as exc:
            logger.warning("Skipping RLS view initialization: %s", exc)

        _schema_initialized = True


def close_client() -> None:
    """Close the cached MySQL connection on process exit."""
    global _client, _schema_initialized
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass
            _client = None
        _schema_initialized = False


atexit.register(close_client)


def get_client() -> Optional[pymysql.connections.Connection]:
    """Retrieve or initialize the MySQL connection gracefully."""
    global _client
    with _lock:
        try:
            if _client is not None:
                _client.ping(reconnect=True)
                _ensure_schema(_client)
                return _client
        except Exception as e:
            logger.warning("Existing MySQL connection lost (%s); reconnecting.", e)
            close_client()

        try:
            connect_kwargs: Dict[str, Any] = {
                "host": config.MYSQL_HOST,
                "port": config.MYSQL_PORT,
                "user": config.MYSQL_USER,
                "password": config.MYSQL_PASSWORD,
                "connect_timeout": 10,
                "read_timeout": 10,
                "write_timeout": 10,
                "autocommit": True,
                "charset": "utf8mb4",
                "cursorclass": DictCursor,
            }
            if getattr(config, "MYSQL_SSL", False):
                import ssl
                ssl_ctx = ssl.create_default_context()
                connect_kwargs["ssl"] = ssl_ctx
            _client = pymysql.connect(**connect_kwargs)
            _ensure_schema(_client)
            logger.info(
                "Successfully connected to MySQL at %s:%s/%s",
                config.MYSQL_HOST,
                config.MYSQL_PORT,
                config.DATABASE_NAME,
            )
        except Exception as e:
            logger.warning("MySQL connection could not be established: %s", e)
            _client = None
        return _client


def get_db() -> Optional[pymysql.connections.Connection]:
    """Retrieve MySQL database connection handle."""
    return get_client()


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_datetime(value: Any, default_now: bool = False) -> Optional[datetime]:
    if value is None:
        return _utc_now_naive() if default_now else None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return _utc_now_naive() if default_now else None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
                try:
                    return datetime.strptime(raw, fmt)
                except ValueError:
                    continue
    return _utc_now_naive() if default_now else None


def _row_to_user(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "user_id": row["user_id"],
        "name": row["name"],
        "email": row["email"],
        "password_hash": row["password_hash"],
        "role": row.get("role", "customer"),
        "email_verified": bool(row.get("email_verified", False)),
        "verified_at": row.get("verified_at"),
        "onboarding_completed": bool(row.get("onboarding_completed", False)),
        "created_at": row.get("created_at"),
    }


def _row_to_application(row: Dict[str, Any]) -> Dict[str, Any]:
    missing_docs = row.get("missing_documents")
    if isinstance(missing_docs, str):
        missing_docs = json.loads(missing_docs)
    return {
        "application_id": row["application_id"],
        "user_id": row.get("user_id"),
        "customer_email": row["customer_email"],
        "customer_name": row["customer_name"],
        "status": row["status"],
        "risk_classification": row["risk_classification"],
        "flagged": bool(row["flagged"]),
        "default_probability": row["default_probability"],
        "missing_documents": missing_docs or [],
        "final_decision": row["final_decision"],
        "notes": row["notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def save_prediction_record(record: Dict[str, Any]) -> Optional[str]:
    """
    Save prediction record to the 'predictions' table.
    Gracefully returns None if database is offline.
    """
    with _lock:
        conn = get_db()
        if conn is None:
            return None
        try:
            doc = dict(record)
            created_at = doc.get("created_at")
            if isinstance(created_at, datetime):
                created_at = created_at.astimezone(timezone.utc).replace(tzinfo=None) if created_at.tzinfo else created_at
            else:
                created_at = _utc_now_naive()
                doc["created_at"] = created_at.isoformat()

            doc["model_version"] = config.MODEL_VERSION
            payload_json = json.dumps(doc, default=str)

            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO predictions (model_version, default_probability, band, decision, payload, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        doc.get("model_version"),
                        doc.get("default_probability"),
                        doc.get("band"),
                        doc.get("decision"),
                        payload_json,
                        created_at,
                    ),
                )
                return str(cur.lastrowid)
        except Exception as e:
            logger.error("Failed to save prediction record: %s", e)
            return None


def get_prediction_history(limit: int = 50) -> List[Dict[str, Any]]:
    """Retrieve recent prediction history from MySQL."""
    with _lock:
        conn = get_db()
        if conn is None:
            return []
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT payload FROM predictions ORDER BY created_at DESC, id DESC LIMIT %s",
                    (int(limit),),
                )
                rows = cur.fetchall()
            results: List[Dict[str, Any]] = []
            for row in rows:
                payload = row.get("payload")
                if isinstance(payload, str):
                    results.append(json.loads(payload))
                elif isinstance(payload, dict):
                    results.append(payload)
            return results
        except Exception as e:
            logger.error("Failed to fetch prediction history: %s", e)
            return []


# ---------------------------------------------------------------------------
# In-memory fallbacks when MySQL is offline (keeps workflows & tests working)
# ---------------------------------------------------------------------------
_mem_users: Dict[str, Dict[str, Any]] = {}
_mem_applications: Dict[str, Dict[str, Any]] = {}
_mem_email_logs: List[Dict[str, Any]] = []
_mem_latest_batch: Optional[Dict[str, Any]] = None
_mem_auth_tokens: List[Dict[str, Any]] = []
_revoked_jtis: Dict[str, int] = {}
_mem_analytics_events: Deque[Dict[str, Any]] = deque(maxlen=500)
_mem_error_events: Deque[Dict[str, Any]] = deque(maxlen=500)


def create_user(user_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Persist a new user in MySQL (or in-memory fallback)."""
    email = user_doc["email"].strip().lower()
    now = _utc_now_naive()
    with _lock:
        conn = get_db()
        doc = dict(user_doc)
        doc["email"] = email
        doc.setdefault("role", "customer")
        doc["email_verified"] = bool(doc.get("email_verified", False))
        doc.setdefault("verified_at", None)
        doc["onboarding_completed"] = bool(doc.get("onboarding_completed", False))
        doc.setdefault("created_at", now)

        if conn is not None:
            with conn.cursor() as cur:
                cur.execute("SELECT user_id FROM users WHERE email = %s LIMIT 1", (email,))
                if cur.fetchone():
                    raise ValueError("User with this email already exists.")
                cur.execute(
                    """
                    INSERT INTO users (
                        user_id, name, email, password_hash, role,
                        email_verified, verified_at, onboarding_completed, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        doc["user_id"],
                        doc["name"],
                        doc["email"],
                        doc["password_hash"],
                        doc["role"],
                        1 if doc["email_verified"] else 0,
                        _parse_datetime(doc.get("verified_at")),
                        1 if doc["onboarding_completed"] else 0,
                        _parse_datetime(doc["created_at"], default_now=True),
                    ),
                )
                return doc

        if email in _mem_users:
            raise ValueError("User with this email already exists.")
        _mem_users[email] = doc
        return dict(doc)


def get_user_by_email(email: str) -> Optional[Dict[str, Any]]:
    """Fetch a user by email from MySQL or in-memory fallback."""
    normalized = email.strip().lower()
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT user_id, name, email, password_hash, role,
                           email_verified, verified_at, onboarding_completed, created_at
                    FROM users WHERE email = %s LIMIT 1
                    """,
                    (normalized,),
                )
                row = cur.fetchone()
                if row:
                    return _row_to_user(row)
        mem = _mem_users.get(normalized)
        return _row_to_user(mem) if mem else None


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a user by user_id from MySQL or in-memory fallback."""
    uid = (user_id or "").strip()
    if not uid:
        return None
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT user_id, name, email, password_hash, role,
                           email_verified, verified_at, onboarding_completed, created_at
                    FROM users WHERE user_id = %s LIMIT 1
                    """,
                    (uid,),
                )
                row = cur.fetchone()
                if row:
                    return _row_to_user(row)
        for mem in _mem_users.values():
            if mem.get("user_id") == uid:
                return _row_to_user(mem)
        return None


def update_user_password(email: str, new_password_hash: str) -> bool:
    """Update a user's password_hash in MySQL and in-memory fallback."""
    normalized = email.strip().lower()
    with _lock:
        updated = False
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id FROM users WHERE email = %s LIMIT 1",
                    (normalized,),
                )
                if cur.fetchone() is not None:
                    cur.execute(
                        "UPDATE users SET password_hash = %s WHERE email = %s",
                        (new_password_hash, normalized),
                    )
                    updated = True
        if normalized in _mem_users:
            _mem_users[normalized]["password_hash"] = new_password_hash
            updated = True
        return updated


def mark_user_verified(email: str) -> bool:
    """Mark a user's email address as verified."""
    normalized = email.strip().lower()
    now = _utc_now_naive()
    with _lock:
        updated = False
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id FROM users WHERE email = %s LIMIT 1",
                    (normalized,),
                )
                if cur.fetchone() is not None:
                    cur.execute(
                        "UPDATE users SET email_verified = 1, verified_at = %s WHERE email = %s",
                        (now, normalized),
                    )
                    updated = True
        if normalized in _mem_users:
            _mem_users[normalized]["email_verified"] = True
            _mem_users[normalized]["verified_at"] = now
            updated = True
        return updated


def set_user_onboarding(email: str, completed: bool = True) -> Optional[Dict[str, Any]]:
    """Update user onboarding_completed flag and return the updated user."""
    normalized = email.strip().lower()
    flag = bool(completed)
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET onboarding_completed = %s WHERE email = %s",
                    (1 if flag else 0, normalized),
                )
        if normalized in _mem_users:
            _mem_users[normalized]["onboarding_completed"] = flag
        return get_user_by_email(normalized)


def delete_user_account(user_id: Optional[str], email: str) -> bool:
    """Permanently delete a user, their auth tokens, and their owned applications."""
    norm_email = (email or "").strip().lower()
    norm_uid = (user_id or "").strip()
    with _lock:
        deleted = False
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                if norm_uid and norm_email:
                    cur.execute(
                        "DELETE FROM auth_tokens WHERE user_id = %s OR email = %s",
                        (norm_uid, norm_email),
                    )
                    cur.execute(
                        "DELETE FROM applications WHERE user_id = %s OR LOWER(customer_email) = %s",
                        (norm_uid, norm_email),
                    )
                    cur.execute(
                        "DELETE FROM users WHERE user_id = %s OR email = %s",
                        (norm_uid, norm_email),
                    )
                elif norm_email:
                    cur.execute("DELETE FROM auth_tokens WHERE email = %s", (norm_email,))
                    cur.execute(
                        "DELETE FROM applications WHERE LOWER(customer_email) = %s",
                        (norm_email,),
                    )
                    cur.execute("DELETE FROM users WHERE email = %s", (norm_email,))
                elif norm_uid:
                    cur.execute("DELETE FROM auth_tokens WHERE user_id = %s", (norm_uid,))
                    cur.execute("DELETE FROM applications WHERE user_id = %s", (norm_uid,))
                    cur.execute("DELETE FROM users WHERE user_id = %s", (norm_uid,))
                if cur.rowcount > 0:
                    deleted = True

        # Always purge in-memory state so re-registration never inherits old records
        if norm_email and norm_email in _mem_users:
            _mem_users.pop(norm_email, None)
            deleted = True
        if norm_uid:
            matching_emails = [
                k for k, v in _mem_users.items() if v.get("user_id") == norm_uid
            ]
            for k in matching_emails:
                _mem_users.pop(k, None)
                deleted = True

        _mem_auth_tokens[:] = [
            t
            for t in _mem_auth_tokens
            if not (
                (norm_uid and t.get("user_id") == norm_uid)
                or (norm_email and (t.get("email") or "").lower() == norm_email)
            )
        ]

        app_keys_to_remove = [
            aid
            for aid, app_doc in _mem_applications.items()
            if (norm_uid and app_doc.get("user_id") == norm_uid)
            or (norm_email and (app_doc.get("customer_email") or "").strip().lower() == norm_email)
        ]
        for aid in app_keys_to_remove:
            _mem_applications.pop(aid, None)

        return deleted


# ---------------------------------------------------------------------------
# Auth Tokens (email verification / password reset) & Revoked JWT JTIs
# ---------------------------------------------------------------------------
def create_auth_token(
    email: str,
    user_id: str,
    purpose: str,
    token_hash: str,
    expires_at: datetime,
) -> None:
    """Create a single-use hashed auth token, invalidating prior unused ones for (email, purpose)."""
    norm_email = email.strip().lower()
    now = _utc_now_naive()
    exp_naive = _parse_datetime(expires_at, default_now=True)
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE auth_tokens
                    SET used_at = %s
                    WHERE email = %s AND purpose = %s AND used_at IS NULL
                    """,
                    (now, norm_email, purpose),
                )
                cur.execute(
                    """
                    INSERT INTO auth_tokens (
                        token_hash, user_id, email, purpose, expires_at, used_at, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, NULL, %s)
                    """,
                    (token_hash, user_id, norm_email, purpose, exp_naive, now),
                )

        for tok in _mem_auth_tokens:
            if (
                tok["email"] == norm_email
                and tok["purpose"] == purpose
                and tok["used_at"] is None
            ):
                tok["used_at"] = now
        _mem_auth_tokens.append(
            {
                "token_hash": token_hash,
                "user_id": user_id,
                "email": norm_email,
                "purpose": purpose,
                "expires_at": exp_naive,
                "used_at": None,
                "created_at": now,
            }
        )
        if len(_mem_auth_tokens) > 2000:
            del _mem_auth_tokens[:-1000]


def consume_auth_token(email: str, purpose: str, token_hash: str) -> bool:
    """Verify and consume a single-use hashed auth token if valid and unexpired."""
    norm_email = email.strip().lower()
    now = _utc_now_naive()
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, expires_at
                    FROM auth_tokens
                    WHERE email = %s AND purpose = %s AND token_hash = %s AND used_at IS NULL
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (norm_email, purpose, token_hash),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                exp = _parse_datetime(row.get("expires_at"))
                if exp is None or exp < now:
                    return False
                cur.execute(
                    "UPDATE auth_tokens SET used_at = %s WHERE id = %s AND used_at IS NULL",
                    (now, row["id"]),
                )
                consumed = cur.rowcount > 0
                if consumed:
                    for tok in _mem_auth_tokens:
                        if (
                            tok["email"] == norm_email
                            and tok["purpose"] == purpose
                            and tok["token_hash"] == token_hash
                            and tok["used_at"] is None
                        ):
                            tok["used_at"] = now
                return consumed

        for tok in reversed(_mem_auth_tokens):
            if (
                tok["email"] == norm_email
                and tok["purpose"] == purpose
                and tok["token_hash"] == token_hash
                and tok["used_at"] is None
            ):
                exp = _parse_datetime(tok.get("expires_at"))
                if exp is None or exp < now:
                    return False
                tok["used_at"] = now
                return True
        return False


def revoke_token(jti: str, expires_at: int) -> None:
    """Record a JWT token ID (jti) as revoked until its expiration timestamp."""
    if not jti:
        return
    now_ts = int(time.time())
    now_dt = _utc_now_naive()
    with _lock:
        if len(_revoked_jtis) > 5000:
            expired_keys = [k for k, exp in _revoked_jtis.items() if exp < now_ts]
            for k in expired_keys:
                _revoked_jtis.pop(k, None)
        _revoked_jtis[jti] = int(expires_at)
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO revoked_tokens (jti, expires_at, created_at)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE expires_at = VALUES(expires_at)
                        """,
                        (jti, int(expires_at), now_dt),
                    )
            except Exception as exc:
                logger.error("Failed to persist revoked token: %s", exc)


def is_token_revoked(jti: str) -> bool:
    """Check whether a JWT token ID (jti) has been revoked."""
    if not jti:
        return False
    with _lock:
        if jti in _revoked_jtis:
            return True
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT jti, expires_at FROM revoked_tokens WHERE jti = %s LIMIT 1",
                        (jti,),
                    )
                    row = cur.fetchone()
                    if row is not None:
                        _revoked_jtis[jti] = int(row["expires_at"])
                        return True
            except Exception as exc:
                logger.error("Failed to check revoked token: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Applications & Row-Level Security (RLS)
# ---------------------------------------------------------------------------
def _owns_application(app_doc: Dict[str, Any], email: str, user_id: Optional[str]) -> bool:
    row_uid = app_doc.get("user_id")
    row_email = (app_doc.get("customer_email") or "").strip().lower()
    if row_uid:
        return bool(user_id and row_uid == user_id)
    return bool(email and row_email == email)


def save_application(app_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Persist a new credit application."""
    now = _utc_now_naive()
    doc = dict(app_doc)
    doc.setdefault("user_id", None)
    doc.setdefault("created_at", now)
    doc.setdefault("updated_at", now)
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO applications (
                        application_id, user_id, customer_email, customer_name, status,
                        risk_classification, flagged, default_probability,
                        missing_documents, final_decision, notes, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        doc["application_id"],
                        doc.get("user_id"),
                        doc["customer_email"],
                        doc["customer_name"],
                        doc["status"],
                        doc["risk_classification"],
                        1 if doc.get("flagged") else 0,
                        doc.get("default_probability"),
                        json.dumps(doc.get("missing_documents", [])),
                        doc.get("final_decision"),
                        doc.get("notes"),
                        _parse_datetime(doc["created_at"], default_now=True),
                        _parse_datetime(doc["updated_at"], default_now=True),
                    ),
                )
        _mem_applications[doc["application_id"]] = doc
        return doc


def get_application(application_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a credit application by application_id."""
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM applications WHERE application_id = %s LIMIT 1",
                    (application_id,),
                )
                row = cur.fetchone()
                if row:
                    return _row_to_application(row)
        return _mem_applications.get(application_id)


def update_application(application_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Update fields on an existing credit application."""
    patch = dict(updates)
    patch["updated_at"] = _utc_now_naive()
    allowed_cols = {
        "user_id",
        "status",
        "risk_classification",
        "flagged",
        "default_probability",
        "missing_documents",
        "final_decision",
        "notes",
        "updated_at",
    }
    with _lock:
        conn = get_db()
        if conn is not None:
            set_clauses: List[str] = []
            values: List[Any] = []
            for col, val in patch.items():
                if col not in allowed_cols:
                    continue
                set_clauses.append(f"{col} = %s")
                if col == "missing_documents":
                    values.append(json.dumps(val))
                elif col == "flagged":
                    values.append(1 if val else 0)
                else:
                    values.append(val)

            if set_clauses:
                values.append(application_id)
                with conn.cursor() as cur:
                    cur.execute(
                        f"UPDATE applications SET {', '.join(set_clauses)} WHERE application_id = %s",
                        tuple(values),
                    )
            found = get_application(application_id)
            if found is not None:
                _mem_applications[application_id] = found
                return found

        existing = _mem_applications.get(application_id)
        if existing is None:
            return None
        existing.update(patch)
        return existing


def list_applications_for_user(
    user_email: Optional[str],
    user_id: Optional[str],
    is_employee: bool,
) -> List[Dict[str, Any]]:
    """List applications enforcing row-level security for non-employee users."""
    norm_email = (user_email or "").strip().lower()
    norm_uid = (user_id or "").strip() or None
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                if is_employee:
                    cur.execute("SELECT * FROM applications ORDER BY created_at DESC")
                elif norm_uid:
                    cur.execute(
                        """
                        SELECT * FROM applications
                        WHERE user_id = %s OR (user_id IS NULL AND LOWER(customer_email) = %s)
                        ORDER BY created_at DESC
                        """,
                        (norm_uid, norm_email),
                    )
                else:
                    cur.execute(
                        """
                        SELECT * FROM applications
                        WHERE user_id IS NULL AND LOWER(customer_email) = %s
                        ORDER BY created_at DESC
                        """,
                        (norm_email,),
                    )
                return [_row_to_application(row) for row in cur.fetchall()]

        items = [dict(v) for v in _mem_applications.values()]
        if not is_employee:
            items = [v for v in items if _owns_application(v, norm_email, norm_uid)]
        items.sort(key=lambda d: str(d.get("created_at", "")), reverse=True)
        return items


def get_application_for_user(
    application_id: str,
    user_email: Optional[str],
    user_id: Optional[str],
    is_employee: bool,
) -> Optional[Dict[str, Any]]:
    """Fetch a single application enforcing ownership (raises PermissionError if owned by another user)."""
    norm_email = (user_email or "").strip().lower()
    norm_uid = (user_id or "").strip() or None
    with _lock:
        app_doc = get_application(application_id)
        if app_doc is None:
            return None
        if is_employee:
            return app_doc
        if _owns_application(app_doc, norm_email, norm_uid):
            return app_doc
        raise PermissionError("You do not have permission to access this application.")


# ---------------------------------------------------------------------------
# Email Logs
# ---------------------------------------------------------------------------
def has_sent_email(idempotency_key: str) -> bool:
    """Check if an email with this idempotency_key has already been sent."""
    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM email_logs WHERE idempotency_key = %s AND success = 1 LIMIT 1",
                    (idempotency_key,),
                )
                if cur.fetchone() is not None:
                    return True
        return any(
            log.get("idempotency_key") == idempotency_key and log.get("success") is True
            for log in _mem_email_logs
        )


def save_email_log(entry: Dict[str, Any]) -> None:
    """Record an email delivery attempt."""
    doc = dict(entry)
    created_at = _utc_now_naive()
    doc.setdefault("created_at", created_at.isoformat())
    with _lock:
        _mem_email_logs.append(doc)
        if len(_mem_email_logs) > 2000:
            del _mem_email_logs[:-1000]
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO email_logs (idempotency_key, success, payload, created_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        doc.get("idempotency_key"),
                        1 if doc.get("success") else 0,
                        json.dumps(doc, default=str),
                        created_at,
                    ),
                )


def get_email_logs(limit: int = 50) -> List[Dict[str, Any]]:
    """Retrieve recent email delivery logs from MySQL or in-memory fallback."""
    with _lock:
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT payload FROM email_logs ORDER BY created_at DESC, id DESC LIMIT %s",
                        (int(limit),),
                    )
                    rows = cur.fetchall()
                results: List[Dict[str, Any]] = []
                for row in rows:
                    payload = row.get("payload")
                    if isinstance(payload, str):
                        results.append(json.loads(payload))
                    elif isinstance(payload, dict):
                        results.append(payload)
                return results
            except Exception as e:
                logger.error("Failed to fetch email logs: %s", e)
        return list(reversed(_mem_email_logs[-int(limit):]))


# ---------------------------------------------------------------------------
# Bulk Prediction Batches
# ---------------------------------------------------------------------------
def save_prediction_batch(records: List[Dict[str, Any]], source_name: str = "uploaded.csv") -> Optional[str]:
    """Persist scored bulk prediction records to bulk_batches and in-memory fallback."""
    global _mem_latest_batch
    batch_id = f"BATCH-{uuid.uuid4().hex[:12].upper()}"
    created_at = _utc_now_naive()
    safe_source = (source_name or "uploaded.csv")[:255]
    batch_doc = {
        "batch_id": batch_id,
        "source_name": safe_source,
        "records": list(records),
        "created_at": created_at.isoformat(),
    }
    with _lock:
        _mem_latest_batch = batch_doc
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO bulk_batches (batch_id, source_name, total_count, records_json, created_at)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            batch_id,
                            safe_source,
                            len(records),
                            json.dumps(records, default=str),
                            created_at,
                        ),
                    )
            except Exception as e:
                logger.error("Failed to save prediction batch: %s", e)
        return batch_id


def get_latest_prediction_batch() -> Dict[str, Any]:
    """Retrieve the most recent bulk prediction batch from MySQL or in-memory fallback."""
    with _lock:
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT batch_id, source_name, records_json, created_at
                        FROM bulk_batches
                        ORDER BY id DESC
                        LIMIT 1
                        """
                    )
                    row = cur.fetchone()
                if row is not None:
                    records_raw = row.get("records_json")
                    records = json.loads(records_raw) if isinstance(records_raw, str) else (records_raw or [])
                    created_at = row.get("created_at")
                    created_str = created_at.isoformat() if isinstance(created_at, datetime) else str(created_at)
                    return {
                        "batch_id": row["batch_id"],
                        "source_name": row["source_name"],
                        "records": records,
                        "created_at": created_str,
                    }
            except Exception as e:
                logger.error("Failed to fetch latest prediction batch: %s", e)
        if _mem_latest_batch is not None:
            return dict(_mem_latest_batch)
        return {"records": []}


def clear_prediction_batches() -> None:
    """Clear stored bulk prediction batches from MySQL and in-memory fallback."""
    global _mem_latest_batch
    with _lock:
        _mem_latest_batch = None
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM bulk_batches")
            except Exception as e:
                logger.error("Failed to clear prediction batches: %s", e)


# ---------------------------------------------------------------------------
# Analytics & Error Events
# ---------------------------------------------------------------------------
def save_analytics_event(event: Dict[str, Any]) -> None:
    """Store a sanitized analytics event in MySQL and bounded in-memory buffer."""
    doc = dict(event)
    created_dt = _parse_datetime(doc.get("created_at"), default_now=True)
    doc["created_at"] = created_dt.isoformat()
    props = doc.get("properties") or {}
    with _lock:
        _mem_analytics_events.append(doc)
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO analytics_events (
                            event_name, view_name, session_id, user_role, properties, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            str(doc.get("event_name") or "unknown")[:64],
                            str(doc["view_name"])[:64] if doc.get("view_name") else None,
                            str(doc["session_id"])[:64] if doc.get("session_id") else None,
                            str(doc["user_role"])[:32] if doc.get("user_role") else None,
                            json.dumps(props, default=str),
                            created_dt,
                        ),
                    )
            except Exception as exc:
                logger.error("Failed to persist analytics event: %s", exc)


def get_analytics_summary(limit: int = 100) -> Dict[str, Any]:
    """Return aggregated analytics counts and recent events."""
    safe_limit = max(1, min(int(limit), 500))
    with _lock:
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS cnt FROM analytics_events")
                    total_events = int((cur.fetchone() or {}).get("cnt", 0))

                    cur.execute(
                        "SELECT event_name, COUNT(*) AS cnt FROM analytics_events GROUP BY event_name"
                    )
                    by_event = {row["event_name"]: int(row["cnt"]) for row in cur.fetchall()}

                    cur.execute(
                        """
                        SELECT view_name, COUNT(*) AS cnt
                        FROM analytics_events
                        WHERE view_name IS NOT NULL
                        GROUP BY view_name
                        """
                    )
                    by_view = {row["view_name"]: int(row["cnt"]) for row in cur.fetchall()}

                    cur.execute(
                        """
                        SELECT event_name, view_name, session_id, user_role, properties, created_at
                        FROM analytics_events
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (safe_limit,),
                    )
                    recent_rows = cur.fetchall()
                recent: List[Dict[str, Any]] = []
                for row in recent_rows:
                    props = row.get("properties")
                    if isinstance(props, str):
                        props = json.loads(props)
                    created_at = row.get("created_at")
                    recent.append(
                        {
                            "event_name": row.get("event_name"),
                            "view_name": row.get("view_name"),
                            "session_id": row.get("session_id"),
                            "user_role": row.get("user_role"),
                            "properties": props or {},
                            "created_at": created_at.isoformat() if isinstance(created_at, datetime) else str(created_at),
                        }
                    )
                return {
                    "total_events": total_events,
                    "by_event": by_event,
                    "by_view": by_view,
                    "recent": recent,
                }
            except Exception as exc:
                logger.error("Failed to fetch analytics summary: %s", exc)

        events = list(_mem_analytics_events)
        by_event: Dict[str, int] = {}
        by_view: Dict[str, int] = {}
        for ev in events:
            ename = ev.get("event_name") or "unknown"
            by_event[ename] = by_event.get(ename, 0) + 1
            vname = ev.get("view_name")
            if vname:
                by_view[vname] = by_view.get(vname, 0) + 1
        return {
            "total_events": len(events),
            "by_event": by_event,
            "by_view": by_view,
            "recent": list(reversed(events[-safe_limit:])),
        }


def save_error_event(event: Dict[str, Any]) -> None:
    """Store a sanitized error event in MySQL and bounded in-memory buffer."""
    doc = dict(event)
    created_dt = _parse_datetime(doc.get("created_at"), default_now=True)
    doc["created_at"] = created_dt.isoformat()
    with _lock:
        _mem_error_events.append(doc)
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO error_events (
                            error_id, source, path, error_type, message, status_code, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            str(doc.get("error_id") or "")[:32],
                            str(doc.get("source") or "backend")[:32],
                            str(doc["path"])[:255] if doc.get("path") else None,
                            str(doc.get("error_type") or "Error")[:128],
                            str(doc.get("message") or "")[:512],
                            doc.get("status_code"),
                            created_dt,
                        ),
                    )
            except Exception as exc:
                logger.error("Failed to persist error event: %s", exc)


def get_recent_error_events(limit: int = 50) -> List[Dict[str, Any]]:
    """Retrieve recent captured error events."""
    safe_limit = max(1, min(int(limit), 500))
    with _lock:
        conn = get_db()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT error_id, source, path, error_type, message, status_code, created_at
                        FROM error_events
                        ORDER BY id DESC
                        LIMIT %s
                        """,
                        (safe_limit,),
                    )
                    rows = cur.fetchall()
                results: List[Dict[str, Any]] = []
                for row in rows:
                    created_at = row.get("created_at")
                    results.append(
                        {
                            "error_id": row.get("error_id"),
                            "source": row.get("source"),
                            "path": row.get("path"),
                            "error_type": row.get("error_type"),
                            "message": row.get("message"),
                            "status_code": row.get("status_code"),
                            "created_at": created_at.isoformat() if isinstance(created_at, datetime) else str(created_at),
                        }
                    )
                return results
            except Exception as exc:
                logger.error("Failed to fetch recent error events: %s", exc)
        return list(reversed(list(_mem_error_events)[-safe_limit:]))


# ---------------------------------------------------------------------------
# Backup & Restore Snapshots
# ---------------------------------------------------------------------------
_BACKUP_TABLES = (
    "predictions",
    "users",
    "applications",
    "email_logs",
    "bulk_batches",
    "auth_tokens",
    "revoked_tokens",
    "analytics_events",
    "error_events",
)


def export_all_tables_snapshot() -> Dict[str, List[Dict[str, Any]]]:
    """Export all tables from MySQL or in-memory fallback structures."""
    with _lock:
        conn = get_db()
        if conn is not None:
            snapshot: Dict[str, List[Dict[str, Any]]] = {}
            with conn.cursor() as cur:
                for table in _BACKUP_TABLES:
                    cur.execute(f"SELECT * FROM `{table}`")
                    rows = cur.fetchall()
                    clean_rows: List[Dict[str, Any]] = []
                    for r in rows:
                        item = dict(r)
                        for k, v in list(item.items()):
                            if isinstance(v, datetime):
                                item[k] = v.isoformat()
                        clean_rows.append(item)
                    snapshot[table] = clean_rows
            return snapshot

        return {
            "predictions": [],
            "users": [dict(u) for u in _mem_users.values()],
            "applications": [dict(a) for a in _mem_applications.values()],
            "email_logs": [dict(e) for e in _mem_email_logs],
            "bulk_batches": [dict(_mem_latest_batch)] if _mem_latest_batch else [],
            "auth_tokens": [dict(t) for t in _mem_auth_tokens],
            "revoked_tokens": [
                {"jti": jti, "expires_at": exp} for jti, exp in _revoked_jtis.items()
            ],
            "analytics_events": [dict(ev) for ev in _mem_analytics_events],
            "error_events": [dict(er) for er in _mem_error_events],
        }


def _json_str(value: Any, default_val: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(default_val if value is None else value, default=str)


def restore_tables_snapshot(snapshot: Dict[str, List[Dict[str, Any]]]) -> Dict[str, int]:
    """Restore a table snapshot into MySQL (if online) and in-memory fallback state."""
    global _mem_latest_batch
    counts: Dict[str, int] = {t: 0 for t in _BACKUP_TABLES}
    if not isinstance(snapshot, dict):
        raise ValueError("Invalid snapshot format.")

    with _lock:
        conn = get_db()
        if conn is not None:
            with conn.cursor() as cur:
                for r in snapshot.get("users", []):
                    cur.execute(
                        """
                        REPLACE INTO users (
                            user_id, name, email, password_hash, role,
                            email_verified, verified_at, onboarding_completed, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            r["user_id"],
                            r["name"],
                            r["email"].strip().lower(),
                            r["password_hash"],
                            r.get("role", "customer"),
                            1 if r.get("email_verified") else 0,
                            _parse_datetime(r.get("verified_at")),
                            1 if r.get("onboarding_completed") else 0,
                            _parse_datetime(r.get("created_at"), default_now=True),
                        ),
                    )
                    counts["users"] += 1

                for r in snapshot.get("applications", []):
                    cur.execute(
                        """
                        REPLACE INTO applications (
                            application_id, user_id, customer_email, customer_name, status,
                            risk_classification, flagged, default_probability,
                            missing_documents, final_decision, notes, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            r["application_id"],
                            r.get("user_id"),
                            r["customer_email"],
                            r["customer_name"],
                            r["status"],
                            r["risk_classification"],
                            1 if r.get("flagged") else 0,
                            r.get("default_probability"),
                            _json_str(r.get("missing_documents"), []),
                            r.get("final_decision"),
                            r.get("notes"),
                            _parse_datetime(r.get("created_at"), default_now=True),
                            _parse_datetime(r.get("updated_at"), default_now=True),
                        ),
                    )
                    counts["applications"] += 1

                for r in snapshot.get("predictions", []):
                    if r.get("id") is not None:
                        cur.execute(
                            """
                            REPLACE INTO predictions (
                                id, model_version, default_probability, band, decision, payload, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["id"],
                                r.get("model_version"),
                                r.get("default_probability"),
                                r.get("band"),
                                r.get("decision"),
                                _json_str(r.get("payload", r), {}),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO predictions (
                                model_version, default_probability, band, decision, payload, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r.get("model_version"),
                                r.get("default_probability"),
                                r.get("band"),
                                r.get("decision"),
                                _json_str(r.get("payload", r), {}),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    counts["predictions"] += 1

                for r in snapshot.get("email_logs", []):
                    payload_val = r.get("payload") if "payload" in r else r
                    if r.get("id") is not None:
                        cur.execute(
                            """
                            REPLACE INTO email_logs (id, idempotency_key, success, payload, created_at)
                            VALUES (%s, %s, %s, %s, %s)
                            """,
                            (
                                r["id"],
                                r.get("idempotency_key"),
                                1 if r.get("success") else 0,
                                _json_str(payload_val, {}),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO email_logs (idempotency_key, success, payload, created_at)
                            VALUES (%s, %s, %s, %s)
                            """,
                            (
                                r.get("idempotency_key"),
                                1 if r.get("success") else 0,
                                _json_str(payload_val, {}),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    counts["email_logs"] += 1

                for r in snapshot.get("bulk_batches", []):
                    records_raw = r.get("records_json")
                    if records_raw is None:
                        records_list = r.get("records", [])
                        records_json = _json_str(records_list, [])
                        total_count = r.get("total_count", len(records_list))
                    else:
                        records_json = _json_str(records_raw, [])
                        total_count = r.get("total_count", 0)
                    if r.get("id") is not None:
                        cur.execute(
                            """
                            REPLACE INTO bulk_batches (id, batch_id, source_name, total_count, records_json, created_at)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["id"],
                                r["batch_id"],
                                r.get("source_name", "uploaded.csv"),
                                total_count,
                                records_json,
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO bulk_batches (batch_id, source_name, total_count, records_json, created_at)
                            VALUES (%s, %s, %s, %s, %s)
                            """,
                            (
                                r["batch_id"],
                                r.get("source_name", "uploaded.csv"),
                                total_count,
                                records_json,
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    counts["bulk_batches"] += 1

                for r in snapshot.get("auth_tokens", []):
                    if r.get("id") is not None:
                        cur.execute(
                            """
                            REPLACE INTO auth_tokens (
                                id, token_hash, user_id, email, purpose, expires_at, used_at, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["id"],
                                r["token_hash"],
                                r["user_id"],
                                r["email"].strip().lower(),
                                r["purpose"],
                                _parse_datetime(r.get("expires_at"), default_now=True),
                                _parse_datetime(r.get("used_at")),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO auth_tokens (
                                token_hash, user_id, email, purpose, expires_at, used_at, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["token_hash"],
                                r["user_id"],
                                r["email"].strip().lower(),
                                r["purpose"],
                                _parse_datetime(r.get("expires_at"), default_now=True),
                                _parse_datetime(r.get("used_at")),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    counts["auth_tokens"] += 1

                for r in snapshot.get("revoked_tokens", []):
                    cur.execute(
                        """
                        REPLACE INTO revoked_tokens (jti, expires_at, created_at)
                        VALUES (%s, %s, %s)
                        """,
                        (
                            r["jti"],
                            int(r["expires_at"]),
                            _parse_datetime(r.get("created_at"), default_now=True),
                        ),
                    )
                    counts["revoked_tokens"] += 1

                for r in snapshot.get("analytics_events", []):
                    if r.get("id") is not None:
                        cur.execute(
                            """
                            REPLACE INTO analytics_events (
                                id, event_name, view_name, session_id, user_role, properties, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["id"],
                                r["event_name"],
                                r.get("view_name"),
                                r.get("session_id"),
                                r.get("user_role"),
                                _json_str(r.get("properties"), {}),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO analytics_events (
                                event_name, view_name, session_id, user_role, properties, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["event_name"],
                                r.get("view_name"),
                                r.get("session_id"),
                                r.get("user_role"),
                                _json_str(r.get("properties"), {}),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    counts["analytics_events"] += 1

                for r in snapshot.get("error_events", []):
                    if r.get("id") is not None:
                        cur.execute(
                            """
                            REPLACE INTO error_events (
                                id, error_id, source, path, error_type, message, status_code, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["id"],
                                r["error_id"],
                                r["source"],
                                r.get("path"),
                                r["error_type"],
                                r["message"],
                                r.get("status_code"),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    else:
                        cur.execute(
                            """
                            INSERT INTO error_events (
                                error_id, source, path, error_type, message, status_code, created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                r["error_id"],
                                r["source"],
                                r.get("path"),
                                r["error_type"],
                                r["message"],
                                r.get("status_code"),
                                _parse_datetime(r.get("created_at"), default_now=True),
                            ),
                        )
                    counts["error_events"] += 1

        # Always restore in-memory fallback structures
        _mem_users.clear()
        for r in snapshot.get("users", []):
            norm = r["email"].strip().lower()
            user_entry = dict(r)
            user_entry["email"] = norm
            user_entry["email_verified"] = bool(user_entry.get("email_verified", False))
            user_entry["onboarding_completed"] = bool(user_entry.get("onboarding_completed", False))
            _mem_users[norm] = user_entry
            if conn is None:
                counts["users"] += 1

        _mem_applications.clear()
        for r in snapshot.get("applications", []):
            app_entry = dict(r)
            missing_docs = app_entry.get("missing_documents")
            if isinstance(missing_docs, str):
                app_entry["missing_documents"] = json.loads(missing_docs)
            app_entry["flagged"] = bool(app_entry.get("flagged", False))
            _mem_applications[app_entry["application_id"]] = app_entry
            if conn is None:
                counts["applications"] += 1

        _mem_email_logs.clear()
        for r in snapshot.get("email_logs", []):
            if "payload" in r:
                payload = r["payload"]
                if isinstance(payload, str):
                    payload = json.loads(payload)
                _mem_email_logs.append(dict(payload))
            else:
                _mem_email_logs.append(dict(r))
            if conn is None:
                counts["email_logs"] += 1

        batches = snapshot.get("bulk_batches", [])
        if batches:
            last = batches[-1]
            records_raw = last.get("records_json")
            if records_raw is not None:
                records_val = json.loads(records_raw) if isinstance(records_raw, str) else records_raw
            else:
                records_val = last.get("records", [])
            _mem_latest_batch = {
                "batch_id": last["batch_id"],
                "source_name": last.get("source_name", "uploaded.csv"),
                "records": list(records_val or []),
                "created_at": str(last.get("created_at", "")),
            }
            if conn is None:
                counts["bulk_batches"] = len(batches)
        else:
            _mem_latest_batch = None

        _mem_auth_tokens.clear()
        for r in snapshot.get("auth_tokens", []):
            tok = dict(r)
            tok["expires_at"] = _parse_datetime(tok.get("expires_at"), default_now=True)
            tok["used_at"] = _parse_datetime(tok.get("used_at"))
            tok["created_at"] = _parse_datetime(tok.get("created_at"), default_now=True)
            _mem_auth_tokens.append(tok)
            if conn is None:
                counts["auth_tokens"] += 1

        _revoked_jtis.clear()
        for r in snapshot.get("revoked_tokens", []):
            _revoked_jtis[r["jti"]] = int(r["expires_at"])
            if conn is None:
                counts["revoked_tokens"] += 1

        _mem_analytics_events.clear()
        for r in snapshot.get("analytics_events", []):
            ev = dict(r)
            if isinstance(ev.get("properties"), str):
                ev["properties"] = json.loads(ev["properties"])
            _mem_analytics_events.append(ev)
            if conn is None:
                counts["analytics_events"] += 1

        _mem_error_events.clear()
        for r in snapshot.get("error_events", []):
            _mem_error_events.append(dict(r))
            if conn is None:
                counts["error_events"] += 1

        if conn is None:
            counts["predictions"] = len(snapshot.get("predictions", []))

        return counts
