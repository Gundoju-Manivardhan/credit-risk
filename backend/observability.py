"""Error tracking and product analytics observability for CreditRisk-X."""
from datetime import datetime, timezone
import json
import logging
import os
import secrets
import threading
from typing import Any, Dict, Optional
import urllib.parse
import urllib.request

import config
import database

logger = logging.getLogger("creditrisk_x.observability")

_SENSITIVE_SUBSTRINGS = (
    "password",
    "secret",
    "token",
    "authorization",
    "employee_key",
    "api_key",
    "apikey",
    "credential",
    "private_key",
)


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower().replace("-", "_")
    return any(part in low for part in _SENSITIVE_SUBSTRINGS)


def sanitize_data(value: Any, depth: int = 0) -> Any:
    """Recursively scrub sensitive keys and bound nesting depth."""
    if depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = "[REDACTED]"
            else:
                sanitized[key_str] = sanitize_data(v, depth + 1)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [sanitize_data(item, depth + 1) for item in value[:50]]
    if isinstance(value, str):
        if value.lower().startswith("bearer "):
            return "Bearer [REDACTED]"
        return value[:500]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:500]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def _post_json_async(url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> None:
    """Send non-blocking fire-and-forget JSON POST on a daemon thread."""
    if not url:
        return

    def _worker() -> None:
        try:
            req_headers = {
                "Content-Type": "application/json",
                "User-Agent": "Abhaya-Observability/1.0",
            }
            if headers:
                req_headers.update(headers)
            req = urllib.request.Request(
                url,
                data=json.dumps(payload, default=str).encode("utf-8"),
                headers=req_headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2):
                pass
        except Exception as exc:
            logger.debug("Optional observability forward failed: %s", type(exc).__name__)

    threading.Thread(target=_worker, daemon=True).start()


def _forward_to_sentry(event: Dict[str, Any]) -> None:
    dsn = os.getenv("SENTRY_DSN", config.SENTRY_DSN).strip()
    if not dsn:
        return
    try:
        parsed = urllib.parse.urlparse(dsn)
        public_key = parsed.username or ""
        host = parsed.hostname or ""
        project_id = parsed.path.strip("/").split("/")[-1] if parsed.path else ""
        if not (parsed.scheme and host and public_key and project_id):
            return
        port_part = f":{parsed.port}" if parsed.port else ""
        base_path = "/".join(parsed.path.strip("/").split("/")[:-1])
        prefix = f"/{base_path}" if base_path else ""
        store_url = f"{parsed.scheme}://{host}{port_part}{prefix}/api/{project_id}/store/"
        sentry_payload = {
            "event_id": secrets.token_hex(16),
            "platform": "python",
            "environment": os.getenv("APP_ENV", config.APP_ENV),
            "level": "error",
            "message": f"{event.get('error_type')}: {event.get('message')}",
            "tags": {
                "source": event.get("source"),
                "error_id": event.get("error_id"),
            },
            "extra": sanitize_data(event),
        }
        auth_header = (
            f"Sentry sentry_version=7, sentry_key={public_key}, "
            "sentry_client=abhaya-observability/1.0"
        )
        _post_json_async(store_url, sentry_payload, headers={"X-Sentry-Auth": auth_header})
    except Exception as exc:
        logger.debug("Invalid SENTRY_DSN ignored: %s", type(exc).__name__)


def capture_exception(
    exc: Exception,
    path: str = "",
    method: str = "",
    status_code: int = 500,
    user_sub: Optional[str] = None,
) -> str:
    """Record a backend exception safely and return its generated error_id."""
    error_id = f"ERR-{secrets.token_hex(4).upper()}"
    safe_msg = str(exc or type(exc).__name__)[:500]
    event: Dict[str, Any] = {
        "error_id": error_id,
        "source": "backend",
        "path": str(path or "")[:255],
        "method": str(method or "")[:16],
        "error_type": type(exc).__name__[:128],
        "message": safe_msg,
        "status_code": int(status_code),
        "created_at": _utc_now_iso(),
    }
    try:
        database.save_error_event(event)
    except Exception as db_exc:
        logger.warning("Could not store error event %s: %s", error_id, db_exc)

    _forward_to_sentry({**event, "user_sub_present": bool(user_sub)})
    return error_id


def capture_frontend_error(payload: Dict[str, Any]) -> str:
    """Sanitize and record a client-side error report, returning its error_id."""
    error_id = f"ERR-{secrets.token_hex(4).upper()}"
    clean = sanitize_data(payload) if isinstance(payload, dict) else {}
    if not isinstance(clean, dict):
        clean = {}

    raw_status = clean.get("status_code")
    status_code: Optional[int] = None
    if isinstance(raw_status, int) and 100 <= raw_status <= 599:
        status_code = raw_status

    event: Dict[str, Any] = {
        "error_id": error_id,
        "source": str(clean.get("source") or "frontend")[:32],
        "path": str(clean.get("path") or "")[:255],
        "error_type": str(clean.get("error_type") or "ClientError")[:128],
        "message": str(clean.get("message") or "Unknown client error")[:500],
        "status_code": status_code,
        "created_at": _utc_now_iso(),
    }
    try:
        database.save_error_event(event)
    except Exception as db_exc:
        logger.warning("Could not store frontend error event %s: %s", error_id, db_exc)

    _forward_to_sentry(event)
    return error_id


def _bound_properties(props: Dict[str, Any], max_bytes: int = 2048) -> Dict[str, Any]:
    encoded = json.dumps(props, default=str).encode("utf-8")
    if len(encoded) <= max_bytes:
        return props
    bounded: Dict[str, Any] = {}
    for k, v in props.items():
        candidate = {**bounded, k: v}
        if len(json.dumps(candidate, default=str).encode("utf-8")) > max_bytes:
            break
        bounded[k] = v
    return bounded


def track_analytics_event(
    event_name: str,
    view: Optional[str] = None,
    properties: Optional[Dict[str, Any]] = None,
    session_id: Optional[str] = None,
    user_role: Optional[str] = None,
) -> Dict[str, Any]:
    """Sanitize, store, and optionally forward a product analytics event."""
    clean_props = sanitize_data(properties or {})
    if not isinstance(clean_props, dict):
        clean_props = {}
    clean_props = _bound_properties(clean_props, max_bytes=2048)

    event: Dict[str, Any] = {
        "event_name": str(event_name or "unknown").strip()[:64] or "unknown",
        "view_name": str(view).strip()[:64] if view else None,
        "session_id": str(session_id).strip()[:64] if session_id else None,
        "user_role": str(user_role).strip()[:32] if user_role else None,
        "properties": clean_props,
        "created_at": _utc_now_iso(),
    }
    try:
        database.save_analytics_event(event)
    except Exception as db_exc:
        logger.warning("Could not store analytics event: %s", db_exc)

    endpoint = os.getenv("ANALYTICS_ENDPOINT", config.ANALYTICS_ENDPOINT).strip()
    if endpoint:
        _post_json_async(endpoint, event)

    return event
