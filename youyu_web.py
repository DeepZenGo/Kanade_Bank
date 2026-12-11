"""Local-only HTTP server and on-demand Web UI lifecycle controller for Youyu.

Normal operation (mode='on-demand') keeps the SQLite WAL ledger running in the
background with zero Web UI server, open ports, or HTML rendering overhead.
The Web UI is started lazily only upon explicit command (CLI `web start`, MCP
`web_ui`, or `serve`), renders live from SQLite, and shuts down either on
command (`web stop` / `POST /api/shutdown`) or automatically after inactivity.
"""

from calendar import monthrange
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
import hashlib
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
import urllib.request
import webbrowser

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None

from youyu import ROOT, _resolve_month_snapshot, execute, render_app_html, resolve_default_db
from youyu_classify import taxonomy_summary
from youyu_report import monthly_report
from youyu_stats import compute_stats
from youyu_store import (
    get_plan,
    list_adjustments,
    list_category_rules,
    list_transactions,
    open_db,
    validate_date,
    validate_month,
)


ALLOWED_ACTIONS = frozenset({
    "status",
    "plan",
    "set_plan",
    "patch_plan",
    "record",
    "record_batch",
    "smart_record",
    "classify_preview",
    "correct",
    "delete",
    "reconcile",
    "delete_adjustment",
    "entries",
    "adjustments",
    "report",
    "stats",
    "categories",
    "manage_rules",
    "simulate",
    "export_backup",
    "import_backup",
})

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
BINDABLE_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
WEB_UI_MODES = ("on-demand", "disabled", "eager")
DEFAULT_WEB_HOST = "127.0.0.1"
DEFAULT_WEB_PORT = 8765
DEFAULT_ON_DEMAND_IDLE_TIMEOUT = 900
MAX_IDLE_TIMEOUT_SECONDS = 86400
MAX_BODY_BYTES = 4 * 1024 * 1024

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DETACHED_PROCS = []
_DETACHED_LOCK = threading.Lock()


def _reap_detached_procs(*, wait_pid=None, timeout=1.5):
    with _DETACHED_LOCK:
        procs = list(_DETACHED_PROCS)
    remaining = []
    for proc in procs:
        if wait_pid is not None and proc.pid == wait_pid:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None:
            remaining.append(proc)
    with _DETACHED_LOCK:
        # Preserve any newly appended procs added concurrently while reaping.
        tracked = {p.pid for p in procs}
        extra = [p for p in _DETACHED_PROCS if p.pid not in tracked and p.poll() is None]
        _DETACHED_PROCS[:] = remaining + extra


def _utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_web_ui_mode(value=None):
    raw = os.environ.get("YOUYU_WEB_UI", "").strip() if value is None else str(value).strip()
    mode = (raw or "on-demand").lower()
    if mode not in WEB_UI_MODES:
        raise ValueError(f"web_ui_mode must be one of {', '.join(WEB_UI_MODES)}")
    return mode


def _validate_local_host(host):
    if not isinstance(host, str) or host.strip().lower() not in BINDABLE_LOCAL_HOSTS:
        raise ValueError("host must be a local address (127.0.0.1, localhost, or ::1)")
    return host.strip().lower()


def _validate_port(port):
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("port must be an integer between 0 and 65535")
    return port


def _validate_idle_timeout(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError("idle_timeout_seconds must be a number between 0 and 86400")
    if not math.isfinite(seconds) or not 0 <= seconds <= MAX_IDLE_TIMEOUT_SECONDS:
        raise ValueError("idle_timeout_seconds must be between 0 and 86400")
    return float(seconds)


def _format_url(host, port):
    bracketed = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{bracketed}:{port}/"


def _resolve_db_path(db_path):
    raw = resolve_default_db() if db_path is None else db_path
    return Path(raw).expanduser().resolve()


def _database_ready(db_path):
    return _resolve_db_path(db_path).is_file()


def _is_local_origin(origin, *, expected_port=None):
    if not origin:
        return True
    try:
        parsed = urlparse(origin)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or host not in LOCAL_HOSTS:
            return False
        if expected_port is not None:
            origin_port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
            if origin_port != expected_port:
                return False
    except ValueError:
        return False
    return True


def _is_local_host_header(host):
    if not host:
        return True
    try:
        parsed = urlparse("http://" + host)
        # Validate port if present so malformed Host headers fail closed (403) rather than 500
        _ = parsed.port
        return (parsed.hostname or "").lower() in LOCAL_HOSTS
    except ValueError:
        return False


def _is_owned_dir_safe(path):
    if not hasattr(os, "getuid"):
        return path.is_dir()
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def _is_owned_file_safe(path):
    if not hasattr(os, "getuid"):
        return path.is_file()
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()


def _private_runtime_dir(resolved_db):
    if hasattr(os, "getuid"):
        uid = os.getuid()
        xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        if xdg:
            xdg_path = Path(xdg)
            if _is_owned_dir_safe(xdg_path):
                return xdg_path / "youyu-web"
        candidate = Path(tempfile.gettempdir()) / f"youyu-web-uid-{uid}"
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            return candidate
        except OSError:
            return resolved_db.parent / ".youyu-runtime"
        if stat.S_ISDIR(st.st_mode) and st.st_uid == uid:
            return candidate
        return resolved_db.parent / ".youyu-runtime"
    return Path(tempfile.gettempdir()) / "youyu-web"


def state_file_path(db_path=None):
    resolved = _resolve_db_path(db_path)
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
    return _private_runtime_dir(resolved) / f"youyu-web-{digest}.json"


def _write_state_file(path, record):
    payload = json.dumps(record, ensure_ascii=False, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if hasattr(os, "getuid"):
        if not _is_owned_dir_safe(path.parent):
            raise PermissionError(f"refusing to write state file in untrusted directory: {path.parent}")
        os.chmod(path.parent, 0o700)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            if os.name == "posix":
                os.chmod(temp, 0o600)
            os.replace(temp, path)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise


def _read_state_file(path):
    try:
        if hasattr(os, "getuid"):
            if not _is_owned_dir_safe(path.parent) or not _is_owned_file_safe(path):
                return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _remove_state_file(path, *, expected_token=None):
    if hasattr(os, "getuid") and path.exists() and not _is_owned_file_safe(path):
        return
    if expected_token is not None:
        current = _read_state_file(path)
        if isinstance(current, dict) and current.get("shutdown_token") != expected_token:
            return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _probe_health(url, timeout=1.0):
    target = url.rstrip("/") + "/api/health"
    req = urllib.request.Request(target, method="GET")
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
    except (URLError, OSError, ValueError):
        return None
    if isinstance(payload, dict) and payload.get("ok") and isinstance(payload.get("result"), dict):
        return payload["result"]
    return None


def _request_remote_shutdown(url, token, timeout=2.0):
    target = url.rstrip("/") + "/api/shutdown"
    body = json.dumps({"token": token}).encode("utf-8")
    req = urllib.request.Request(
        target,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Origin": url.rstrip("/")},
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            return resp.status == 200
    except (URLError, OSError):
        return False


def _open_browser_safely(url):
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class ReusableThreadingHTTPServerV6(ReusableThreadingHTTPServer):
    address_family = socket.AF_INET6


class WebRuntime:
    """Thread-safe runtime metadata, idle tracker, and authenticated shutdown handle."""

    def __init__(self, db_path, host, port, *, idle_timeout_seconds=0, mode="foreground"):
        self.db_path = _resolve_db_path(db_path)
        self.host = host
        self.port = port
        self.mode = mode
        self.idle_timeout_seconds = _validate_idle_timeout(idle_timeout_seconds)
        self.shutdown_token = secrets.token_urlsafe(24)
        self.pid = os.getpid()
        now_iso = _utc_now_iso()
        now_mono = time.monotonic()
        self.started_at = now_iso
        self._lock = threading.Lock()
        self._last_activity_mono = now_mono
        self._last_activity_at = now_iso
        self._ui_rendered_count = 0
        self._stop_event = threading.Event()
        self._shutdown_reason = None
        self._server = None

    @property
    def url(self):
        return _format_url(self.host, self.port)

    @property
    def shutdown_reason(self):
        with self._lock:
            return self._shutdown_reason

    def attach_server(self, server):
        actual_host, actual_port = server.server_address[:2]
        with self._lock:
            self._server = server
            self.host = actual_host
            self.port = actual_port

    def touch(self, *, rendered_ui=False):
        now_mono = time.monotonic()
        now_iso = _utc_now_iso()
        with self._lock:
            self._last_activity_mono = now_mono
            self._last_activity_at = now_iso
            if rendered_ui:
                self._ui_rendered_count += 1

    def verify_shutdown_token(self, token):
        return isinstance(token, str) and bool(token) and hmac.compare_digest(token, self.shutdown_token)

    def live_client_config(self):
        return {
            "live": True,
            "mode": self.mode,
            "idle_timeout_seconds": int(self.idle_timeout_seconds) if self.idle_timeout_seconds.is_integer() else self.idle_timeout_seconds,
            "shutdown_token": self.shutdown_token,
        }

    def health_snapshot(self):
        now_mono = time.monotonic()
        with self._lock:
            idle_seconds = max(0.0, now_mono - self._last_activity_mono)
            timeout = self.idle_timeout_seconds
            remaining = None if timeout <= 0 else max(0.0, timeout - idle_seconds)
            return {
                "running": not self._stop_event.is_set(),
                "mode": self.mode,
                "db_path": str(self.db_path),
                "host": self.host,
                "port": self.port,
                "url": _format_url(self.host, self.port),
                "pid": self.pid,
                "started_at": self.started_at,
                "last_activity_at": self._last_activity_at,
                "idle_seconds": round(idle_seconds, 2),
                "idle_timeout_seconds": int(timeout) if timeout.is_integer() else timeout,
                "idle_remaining_seconds": None if remaining is None else round(remaining, 2),
                "ui_rendered_count": self._ui_rendered_count,
            }

    def state_record(self):
        return {
            "db_path": str(self.db_path),
            "host": self.host,
            "port": self.port,
            "url": self.url,
            "pid": self.pid,
            "mode": self.mode,
            "started_at": self.started_at,
            "idle_timeout_seconds": int(self.idle_timeout_seconds) if self.idle_timeout_seconds.is_integer() else self.idle_timeout_seconds,
            "shutdown_token": self.shutdown_token,
        }

    def request_shutdown(self, *, reason="command", async_call=True):
        with self._lock:
            if self._shutdown_reason is None:
                self._shutdown_reason = reason
            server = self._server
        self._stop_event.set()
        if server is None:
            return
        if async_call:
            threading.Thread(target=server.shutdown, daemon=True).start()
        else:
            server.shutdown()

    def start_idle_watchdog(self):
        if self.idle_timeout_seconds <= 0:
            return None

        def _watch():
            while not self._stop_event.is_set():
                with self._lock:
                    elapsed = time.monotonic() - self._last_activity_mono
                    remaining = self.idle_timeout_seconds - elapsed
                if remaining <= 0:
                    self.request_shutdown(reason="idle_timeout", async_call=True)
                    return
                self._stop_event.wait(timeout=min(1.0, max(0.02, remaining)))

        thread = threading.Thread(target=_watch, name="youyu-web-idle-watchdog", daemon=True)
        thread.start()
        return thread


def load_live_state(db_path, month=None, as_of=None):
    cutoff = validate_date(as_of) if as_of is not None else date.today().isoformat()
    validated_month = validate_month(month) if month is not None else None
    target_month = validated_month or cutoff[:7]
    dest = _resolve_db_path(db_path)
    base_taxonomy = taxonomy_summary()
    if not dest.is_file():
        return {
            "initialized": False,
            "as_of": cutoff,
            "month": target_month,
            "db_path": str(dest),
            "taxonomy": base_taxonomy,
        }
    with closing(open_db(dest, write=False)) as db:
        db.execute("BEGIN")
        envelope = get_plan(db)
        if envelope["plan"] is None:
            return {
                "initialized": False,
                "as_of": cutoff,
                "month": target_month,
                "db_path": str(dest),
                "taxonomy": base_taxonomy,
            }
        plan = envelope["plan"]
        if cutoff < plan["opening_date"]:
            cutoff = plan["opening_date"]
            target_month = validated_month or cutoff[:7]
        year_num, month_num = int(target_month[:4]), int(target_month[5:7])
        target_month_start = f"{target_month}-01"
        target_month_end = f"{target_month}-{monthrange(year_num, month_num)[1]:02d}"
        entries_end = max(cutoff, target_month_end) if as_of is None else cutoff
        entries = list_transactions(db, end=entries_end)
        adjustments = list_adjustments(db, end=entries_end)
        rules = list_category_rules(db)
        snap = _resolve_month_snapshot(db, target_month)
        report = monthly_report(plan, entries, target_month, cutoff, adjustments=adjustments, month_plan_snapshot=snap)
        report["plan_revision"] = envelope["revision"]
        if target_month == cutoff[:7]:
            basis_report = report
            stats_period = "month"
            stats_start = stats_end = None
            stats_entries = entries
        else:
            cutoff_snap = _resolve_month_snapshot(db, cutoff[:7])
            basis_report = monthly_report(
                plan, entries, cutoff[:7], cutoff, adjustments=adjustments, month_plan_snapshot=cutoff_snap
            )
            stats_period = "custom"
            cov = report["coverage"]
            if cov["first_day"] and cov["last_day"]:
                stats_start, stats_end = cov["first_day"], cov["last_day"]
                stats_entries = entries
            else:
                stats_start, stats_end = target_month_start, target_month_end
                stats_entries = []
        month_stats = compute_stats(
            plan,
            stats_entries,
            period=stats_period,
            as_of=cutoff,
            start=stats_start,
            end=stats_end,
            kind="expense",
            month_plan_snapshot=snap,
        )
    return {
        "initialized": True,
        "db_path": str(dest),
        "as_of": cutoff,
        "month": target_month,
        "plan_revision": envelope["revision"],
        "plan": plan,
        "balance_cents": basis_report["actual"]["closing_balance_cents"],
        "actual_report": report,
        "month_stats": month_stats,
        "taxonomy": base_taxonomy,
        "category_rules": rules,
        "entries": entries,
        "adjustments": adjustments,
    }


def _json_response(status, payload):
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return status, "application/json; charset=utf-8", raw


def _reject_nonfinite(token):
    raise ValueError(f"Invalid JSON number: {token}")


def _unique_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _parse_json_body(raw_bytes):
    return json.loads(
        raw_bytes.decode("utf-8"),
        parse_constant=_reject_nonfinite,
        object_pairs_hook=_unique_json_pairs,
    )


def handle_http_request(db_path, method, path, headers=None, body=b"", *, runtime=None):
    """Pure HTTP request dispatcher returning (HTTPStatus, content_type, body_bytes)."""
    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    if not _is_local_host_header(hdrs.get("host", "")):
        return _json_response(HTTPStatus.FORBIDDEN, {"ok": False, "error": "forbidden host"})
    expected_port = runtime.port if runtime is not None else None
    if not _is_local_origin(hdrs.get("origin", ""), expected_port=expected_port):
        return _json_response(HTTPStatus.FORBIDDEN, {"ok": False, "error": "forbidden origin"})

    parsed = urlparse(path)
    if method == "GET":
        if parsed.path in ("/", "/index.html"):
            if runtime is not None:
                runtime.touch(rendered_ui=True)
                html = render_app_html(
                    live=True,
                    title="有余 · 本地实时账本",
                    live_config=runtime.live_client_config(),
                )
            else:
                html = render_app_html(live=True, title="有余 · 本地实时账本")
            return HTTPStatus.OK, "text/html; charset=utf-8", html.encode("utf-8")
        if parsed.path == "/api/health":
            if runtime is not None:
                return _json_response(HTTPStatus.OK, {"ok": True, "result": runtime.health_snapshot()})
            return _json_response(HTTPStatus.OK, {
                "ok": True,
                "result": {"running": True, "db_path": str(_resolve_db_path(db_path))},
            })
        if parsed.path == "/api/state":
            if runtime is not None:
                runtime.touch()
            qs = parse_qs(parsed.query)
            month = qs.get("month", [None])[0]
            as_of = qs.get("as_of", [None])[0]
            try:
                data = load_live_state(db_path, month=month, as_of=as_of)
            except (ValueError, OSError, sqlite3.Error) as exc:
                return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return _json_response(HTTPStatus.OK, {"ok": True, "result": data})
        return _json_response(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    if method == "POST":
        if parsed.path == "/api/shutdown":
            if runtime is None:
                return _json_response(HTTPStatus.NOT_FOUND, {"ok": False, "error": "shutdown not configured"})
            if not body or len(body) > 4096:
                return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid request body size"})
            try:
                payload = _parse_json_body(body)
            except (UnicodeDecodeError, ValueError):
                return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid JSON body"})
            token = payload.get("token") if isinstance(payload, dict) else None
            if not runtime.verify_shutdown_token(token):
                return _json_response(HTTPStatus.FORBIDDEN, {"ok": False, "error": "invalid shutdown token"})
            runtime.request_shutdown(reason="api_shutdown", async_call=True)
            return _json_response(HTTPStatus.OK, {"ok": True, "result": {"stopping": True}})

        if parsed.path != "/api/action":
            return _json_response(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
        ctype = hdrs.get("content-type", "")
        media_type = ctype.split(";", 1)[0].strip().lower() if ctype else ""
        if runtime is not None:
            if not runtime.verify_shutdown_token(hdrs.get("x-youyu-token", "")):
                return _json_response(HTTPStatus.FORBIDDEN, {"ok": False, "error": "missing or invalid session token"})
            if media_type != "application/json":
                return _json_response(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"ok": False, "error": "Content-Type must be application/json"})
            runtime.touch()
        elif media_type and media_type != "application/json":
            return _json_response(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"ok": False, "error": "Content-Type must be application/json"})
        if not body or len(body) > MAX_BODY_BYTES:
            return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid request body size"})
        try:
            payload = _parse_json_body(body)
        except (UnicodeDecodeError, ValueError):
            return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid JSON body"})
        if not isinstance(payload, dict):
            return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "body must be a JSON object"})
        action = payload.get("action")
        params = payload.get("params", {})
        if action not in ALLOWED_ACTIONS:
            return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"unsupported action: {action}"})
        try:
            result = execute(action, params, db_path)
        except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
            return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        return _json_response(HTTPStatus.OK, {"ok": True, "result": result})

    return _json_response(HTTPStatus.METHOD_NOT_ALLOWED, {"ok": False, "error": "method not allowed"})


def make_handler(db_path, *, runtime=None):
    class YouyuHandler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, format, *args):
            return

        def _dispatch(self, method):
            body = b""
            try:
                if method == "POST":
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                    except ValueError:
                        length = -1
                    if length <= 0 or length > MAX_BODY_BYTES:
                        status, ctype, raw = _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid content-length"})
                    else:
                        body = self.rfile.read(length)
                        if len(body) != length:
                            status, ctype, raw = _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "incomplete request body"})
                        else:
                            status, ctype, raw = handle_http_request(db_path, method, self.path, self.headers, body, runtime=runtime)
                else:
                    status, ctype, raw = handle_http_request(db_path, method, self.path, self.headers, body, runtime=runtime)
            except (TimeoutError, socket.timeout):
                status, ctype, raw = _json_response(
                    HTTPStatus.REQUEST_TIMEOUT, {"ok": False, "error": "request body timeout"}
                )
            except Exception:
                status, ctype, raw = _json_response(
                    HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "internal server error"}
                )
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return YouyuHandler


def create_server(db_path=None, host=DEFAULT_WEB_HOST, port=DEFAULT_WEB_PORT, *, runtime=None):
    resolved = _resolve_db_path(db_path)
    checked_host = _validate_local_host(host)
    checked_port = _validate_port(port)
    server_cls = ReusableThreadingHTTPServerV6 if ":" in checked_host else ReusableThreadingHTTPServer
    server = server_cls((checked_host, checked_port), make_handler(resolved, runtime=runtime))
    if runtime is not None:
        runtime.attach_server(server)
    return server


def _detach_stderr_to_devnull():
    try:
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull_fd, 2)
        finally:
            os.close(devnull_fd)
    except OSError:
        pass


def serve_http(
    db_path=None,
    host=DEFAULT_WEB_HOST,
    port=DEFAULT_WEB_PORT,
    *,
    idle_timeout_seconds=0,
    open_browser=False,
    mode="foreground",
    quiet=False,
):
    resolved = _resolve_db_path(db_path)
    checked_host = _validate_local_host(host)
    checked_port = _validate_port(port)
    timeout = _validate_idle_timeout(idle_timeout_seconds)

    runtime = WebRuntime(resolved, checked_host, checked_port, idle_timeout_seconds=timeout, mode=mode)
    server = create_server(resolved, host=checked_host, port=checked_port, runtime=runtime)
    sfile = state_file_path(resolved)
    prev_sigterm = None
    installed_sigterm = False
    try:
        _write_state_file(sfile, runtime.state_record())
        runtime.start_idle_watchdog()

        if quiet:
            _detach_stderr_to_devnull()

        if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM"):
            def _handle_sigterm(signum, frame):
                runtime.request_shutdown(reason="sigterm", async_call=True)
            prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
            installed_sigterm = True

        if open_browser:
            timer = threading.Timer(0.1, _open_browser_safely, args=(runtime.url,))
            timer.daemon = True
            timer.start()

        if not quiet:
            idle_hint = f"｜闲置 {int(timeout)} 秒自动关闭" if timeout > 0 else ""
            print(f"有余本地账本已启动：{runtime.url}  （账本：{resolved}{idle_hint}）", flush=True)
            print("按 Ctrl+C 停止服务（关闭网页不影响后台 SQLite 账本）。", flush=True)
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        runtime.request_shutdown(reason="interrupt", async_call=False)
    finally:
        if installed_sigterm:
            signal.signal(signal.SIGTERM, prev_sigterm)
        runtime._stop_event.set()
        server.server_close()
        _remove_state_file(sfile, expected_token=runtime.shutdown_token)
        if not quiet and runtime.shutdown_reason == "idle_timeout":
            print("有余 Web UI 已因闲置超时自动关闭以节省资源（SQLite 账本不受影响）。", flush=True)


def get_web_ui_status(db_path=None, *, web_ui_mode="on-demand"):
    """Inspect whether the local Web UI is running for db_path without creating any DB file."""
    resolved = _resolve_db_path(db_path)
    mode = resolve_web_ui_mode(web_ui_mode)
    sfile = state_file_path(resolved)
    record = _read_state_file(sfile)
    if record and isinstance(record.get("url"), str):
        health = _probe_health(record["url"], timeout=0.8)
        if health is not None and health.get("db_path") == str(resolved):
            return {
                **health,
                "web_ui_mode": mode,
                "managed_by": "external",
                "database_ready": _database_ready(resolved),
            }
        # Clean up stale state file left by a crashed/killed process.
        _remove_state_file(sfile, expected_token=record.get("shutdown_token"))
    return {
        "running": False,
        "web_ui_mode": mode,
        "db_path": str(resolved),
        "database_ready": _database_ready(resolved),
        "url": None,
        "host": None,
        "port": None,
        "pid": None,
        "idle_timeout_seconds": None,
        "idle_remaining_seconds": None,
        "ui_rendered_count": 0,
    }


def stop_web_ui(db_path=None, *, web_ui_mode="on-demand"):
    """Stop any running Web UI server for db_path while leaving the SQLite ledger untouched."""
    resolved = _resolve_db_path(db_path)
    mode = resolve_web_ui_mode(web_ui_mode)
    sfile = state_file_path(resolved)
    record = _read_state_file(sfile)
    if not record or not isinstance(record.get("url"), str):
        return {
            "running": False,
            "stopped": False,
            "was_running": False,
            "web_ui_mode": mode,
            "db_path": str(resolved),
            "database_ready": _database_ready(resolved),
        }

    url = record["url"]
    token = record.get("shutdown_token", "")
    pid = record.get("pid")
    health = _probe_health(url, timeout=0.8)
    if health is None or health.get("db_path") != str(resolved):
        _remove_state_file(sfile, expected_token=token)
        return {
            "running": False,
            "stopped": False,
            "was_running": False,
            "web_ui_mode": mode,
            "db_path": str(resolved),
            "database_ready": _database_ready(resolved),
        }

    _request_remote_shutdown(url, token, timeout=2.0)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if _probe_health(url, timeout=0.3) is None:
            break
        time.sleep(0.05)

    # Fallback signal only if a separate process did not exit cleanly via HTTP shutdown.
    if _probe_health(url, timeout=0.3) is not None and isinstance(pid, int) and pid > 0 and pid != os.getpid():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        sig_deadline = time.monotonic() + 1.5
        while time.monotonic() < sig_deadline:
            if _probe_health(url, timeout=0.2) is None:
                break
            time.sleep(0.05)

    _remove_state_file(sfile, expected_token=token)
    _reap_detached_procs(wait_pid=pid)
    still_running = _probe_health(url, timeout=0.3) is not None
    return {
        "running": still_running,
        "stopped": not still_running,
        "was_running": True,
        "web_ui_mode": mode,
        "db_path": str(resolved),
        "database_ready": _database_ready(resolved),
        "previous_url": url,
        "previous_pid": pid,
    }


@contextmanager
def _startup_lock(sfile):
    if fcntl is None:
        yield
        return
    sfile.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if hasattr(os, "getuid") and not _is_owned_dir_safe(sfile.parent):
        raise PermissionError(f"refusing to create startup lock in untrusted directory: {sfile.parent}")
    lock_path = sfile.with_suffix(".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def start_background_web_ui(
    db_path=None,
    *,
    host=DEFAULT_WEB_HOST,
    port=DEFAULT_WEB_PORT,
    idle_timeout_seconds=DEFAULT_ON_DEMAND_IDLE_TIMEOUT,
    open_browser=False,
    web_ui_mode="on-demand",
):
    """Spawn a detached local Web UI process on demand and wait until it is ready."""
    resolved = _resolve_db_path(db_path)
    mode = resolve_web_ui_mode(web_ui_mode)
    if mode == "disabled":
        raise ValueError("Web UI is disabled (YOUYU_WEB_UI=disabled); switch to on-demand or run serve manually")
    checked_host = _validate_local_host(host)
    checked_port = _validate_port(port)
    timeout = _validate_idle_timeout(idle_timeout_seconds)

    sfile = state_file_path(resolved)
    with _startup_lock(sfile):
        current = get_web_ui_status(resolved, web_ui_mode=mode)
        if current["running"]:
            opened = _open_browser_safely(current["url"]) if open_browser else False
            return {**current, "already_running": True, "opened_browser": opened}

        cmd = [
            sys.executable,
            str(ROOT / "youyu.py"),
            "--db",
            str(resolved),
            "serve",
            "--host",
            checked_host,
            "--port",
            str(checked_port),
            "--idle-timeout",
            str(int(timeout) if timeout.is_integer() else timeout),
            "--mode",
            "on-demand",
            "--quiet",
        ]
        popen_kwargs = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "cwd": str(ROOT),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True

        _reap_detached_procs()
        with tempfile.TemporaryFile(mode="w+b") as err_file:
            proc = subprocess.Popen(cmd, stderr=err_file, **popen_kwargs)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                status = get_web_ui_status(resolved, web_ui_mode=mode)
                if status["running"] and status.get("pid") == proc.pid:
                    with _DETACHED_LOCK:
                        _DETACHED_PROCS.append(proc)
                    opened = _open_browser_safely(status["url"]) if open_browser else False
                    return {**status, "already_running": False, "opened_browser": opened}
                if proc.poll() is not None:
                    err_file.seek(0)
                    detail = err_file.read().decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"failed to start Web UI (exit {proc.returncode}): {detail or 'unknown error'}")
                time.sleep(0.05)

        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        raise RuntimeError("timed out waiting for on-demand Web UI to become ready")


class OnDemandWebServer:
    """Lazy in-process Web UI manager (zero ports/threads until start() is commanded)."""

    def __init__(
        self,
        db_path,
        *,
        default_host=DEFAULT_WEB_HOST,
        default_port=DEFAULT_WEB_PORT,
        default_idle_timeout=DEFAULT_ON_DEMAND_IDLE_TIMEOUT,
    ):
        self.db_path = _resolve_db_path(db_path)
        self.default_host = _validate_local_host(default_host)
        self.default_port = _validate_port(default_port)
        self.default_idle_timeout = _validate_idle_timeout(default_idle_timeout)
        self._lock = threading.Lock()
        self._server = None
        self._runtime = None
        self._thread = None

    def _is_in_process_running_locked(self):
        return (
            self._thread is not None
            and self._thread.is_alive()
            and self._runtime is not None
        )

    def is_running_in_process(self):
        with self._lock:
            return self._is_in_process_running_locked()

    def status(self, *, web_ui_mode="on-demand"):
        mode = resolve_web_ui_mode(web_ui_mode)
        with self._lock:
            if self._is_in_process_running_locked():
                return {
                    **self._runtime.health_snapshot(),
                    "web_ui_mode": mode,
                    "managed_by": "in-process",
                    "database_ready": _database_ready(self.db_path),
                }
        return get_web_ui_status(self.db_path, web_ui_mode=mode)

    def start(
        self,
        *,
        host=None,
        port=None,
        idle_timeout_seconds=None,
        open_browser=False,
        web_ui_mode="on-demand",
        runtime_mode="on-demand",
    ):
        mode = resolve_web_ui_mode(web_ui_mode)
        if mode == "disabled":
            raise ValueError("Web UI 已禁用（YOUYU_WEB_UI=disabled），当前为纯数据库/文字模式；如需按需启动请改为 on-demand。")
        checked_host = _validate_local_host(self.default_host if host is None else host)
        checked_port = _validate_port(self.default_port if port is None else port)
        timeout = _validate_idle_timeout(
            self.default_idle_timeout if idle_timeout_seconds is None else idle_timeout_seconds
        )

        existing_info = None
        with self._lock:
            if self._is_in_process_running_locked():
                self._runtime.touch()
                existing_info = {
                    **self._runtime.health_snapshot(),
                    "web_ui_mode": mode,
                    "managed_by": "in-process",
                    "database_ready": _database_ready(self.db_path),
                    "already_running": True,
                }
        if existing_info is not None:
            existing_info["opened_browser"] = _open_browser_safely(existing_info["url"]) if open_browser else False
            return existing_info

        external = get_web_ui_status(self.db_path, web_ui_mode=mode)
        if external["running"]:
            opened = _open_browser_safely(external["url"]) if open_browser else False
            return {**external, "already_running": True, "opened_browser": opened}

        with self._lock:
            if self._is_in_process_running_locked():
                self._runtime.touch()
                existing_info = {
                    **self._runtime.health_snapshot(),
                    "web_ui_mode": mode,
                    "managed_by": "in-process",
                    "database_ready": _database_ready(self.db_path),
                    "already_running": True,
                }
            else:
                runtime = WebRuntime(
                    self.db_path,
                    checked_host,
                    checked_port,
                    idle_timeout_seconds=timeout,
                    mode=runtime_mode,
                )
                server = create_server(self.db_path, host=checked_host, port=checked_port, runtime=runtime)
                sfile = state_file_path(self.db_path)
                try:
                    _write_state_file(sfile, runtime.state_record())

                    def _serve():
                        try:
                            server.serve_forever(poll_interval=0.1)
                        finally:
                            runtime._stop_event.set()
                            server.server_close()
                            _remove_state_file(sfile, expected_token=runtime.shutdown_token)
                            with self._lock:
                                if self._runtime is runtime:
                                    self._server = None
                                    self._runtime = None
                                    self._thread = None

                    thread = threading.Thread(target=_serve, name="youyu-on-demand-web", daemon=True)
                    self._server = server
                    self._runtime = runtime
                    self._thread = thread
                    thread.start()
                    runtime.start_idle_watchdog()
                    snapshot = runtime.health_snapshot()
                except BaseException:
                    runtime._stop_event.set()
                    server.server_close()
                    _remove_state_file(sfile, expected_token=runtime.shutdown_token)
                    self._server = None
                    self._runtime = None
                    self._thread = None
                    raise
        if existing_info is not None:
            existing_info["opened_browser"] = _open_browser_safely(existing_info["url"]) if open_browser else False
            return existing_info

        opened = _open_browser_safely(snapshot["url"]) if open_browser else False
        return {
            **snapshot,
            "web_ui_mode": mode,
            "managed_by": "in-process",
            "database_ready": _database_ready(self.db_path),
            "already_running": False,
            "opened_browser": opened,
        }

    def stop(self, *, web_ui_mode="on-demand"):
        mode = resolve_web_ui_mode(web_ui_mode)
        with self._lock:
            runtime = self._runtime
            thread = self._thread
        if runtime is not None and thread is not None and thread.is_alive():
            prev_url = runtime.url
            prev_pid = runtime.pid
            runtime.request_shutdown(reason="stop_command", async_call=True)
            thread.join(timeout=3.0)
            still_running = thread.is_alive()
            return {
                "running": still_running,
                "stopped": not still_running,
                "was_running": True,
                "web_ui_mode": mode,
                "db_path": str(self.db_path),
                "database_ready": _database_ready(self.db_path),
                "previous_url": prev_url,
                "previous_pid": prev_pid,
            }
        return stop_web_ui(self.db_path, web_ui_mode=mode)
