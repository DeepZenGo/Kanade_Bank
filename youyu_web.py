"""Local-only HTTP server connecting the Youyu web UI directly to the SQLite ledger."""

from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, urlparse

from youyu import execute, render_app_html, resolve_default_db


ALLOWED_ACTIONS = frozenset({
    "status",
    "plan",
    "set_plan",
    "patch_plan",
    "record",
    "record_batch",
    "correct",
    "delete",
    "reconcile",
    "delete_adjustment",
    "entries",
    "adjustments",
    "report",
    "simulate",
    "export_backup",
    "import_backup",
})

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
MAX_BODY_BYTES = 4 * 1024 * 1024


def _is_local_origin(origin):
    if not origin:
        return True
    parsed = urlparse(origin)
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in LOCAL_HOSTS


def _is_local_host_header(host):
    if not host:
        return True
    parsed = urlparse("http://" + host)
    return (parsed.hostname or "").lower() in LOCAL_HOSTS


def load_live_state(db_path, month=None, as_of=None):
    cutoff = as_of or date.today().isoformat()
    target_month = month or cutoff[:7]
    dest = Path(db_path).expanduser().resolve()
    if not dest.is_file():
        return {"initialized": False, "as_of": cutoff, "month": target_month, "db_path": str(dest)}
    envelope = execute("plan", {}, dest)
    if envelope["plan"] is None:
        return {"initialized": False, "as_of": cutoff, "month": target_month, "db_path": str(dest)}
    plan = envelope["plan"]
    if cutoff < plan["opening_date"]:
        cutoff = plan["opening_date"]
        target_month = month or cutoff[:7]
    report = execute("report", {"month": target_month, "as_of": cutoff}, dest)
    basis_report = execute("report", {"month": cutoff[:7], "as_of": cutoff}, dest)
    entries = execute("entries", {"end": cutoff}, dest)
    adjustments = execute("adjustments", {"end": cutoff}, dest)
    return {
        "initialized": True,
        "db_path": str(dest),
        "as_of": cutoff,
        "month": target_month,
        "plan_revision": envelope["revision"],
        "plan": plan,
        "balance_cents": basis_report["actual"]["closing_balance_cents"],
        "actual_report": report,
        "entries": entries,
        "adjustments": adjustments,
    }


def _json_response(status, payload):
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return status, "application/json; charset=utf-8", raw


def handle_http_request(db_path, method, path, headers=None, body=b""):
    """Pure HTTP request dispatcher returning (HTTPStatus, content_type, body_bytes)."""
    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    if not _is_local_host_header(hdrs.get("host", "")):
        return _json_response(HTTPStatus.FORBIDDEN, {"ok": False, "error": "forbidden host"})
    if not _is_local_origin(hdrs.get("origin", "")):
        return _json_response(HTTPStatus.FORBIDDEN, {"ok": False, "error": "forbidden origin"})

    parsed = urlparse(path)
    if method == "GET":
        if parsed.path in ("/", "/index.html"):
            html = render_app_html(live=True, title="有余 · 本地实时账本")
            return HTTPStatus.OK, "text/html; charset=utf-8", html.encode("utf-8")
        if parsed.path == "/api/state":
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
        if parsed.path != "/api/action":
            return _json_response(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
        if not body or len(body) > MAX_BODY_BYTES:
            return _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid request body size"})
        try:
            payload = json.loads(body.decode("utf-8"))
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


def make_handler(db_path):
    class YouyuHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _dispatch(self, method):
            body = b""
            if method == "POST":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = -1
                if length <= 0 or length > MAX_BODY_BYTES:
                    status, ctype, raw = _json_response(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid content-length"})
                else:
                    body = self.rfile.read(length)
                    status, ctype, raw = handle_http_request(db_path, method, self.path, self.headers, body)
            else:
                status, ctype, raw = handle_http_request(db_path, method, self.path, self.headers, body)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return YouyuHandler


def create_server(db_path=None, host="127.0.0.1", port=8765):
    resolved = resolve_default_db() if db_path is None else db_path
    return ThreadingHTTPServer((host, port), make_handler(resolved))


def serve_http(db_path=None, host="127.0.0.1", port=8765):
    resolved = resolve_default_db() if db_path is None else db_path
    server = create_server(resolved, host=host, port=port)
    actual_host, actual_port = server.server_address[:2]
    print(f"有余本地账本已启动：http://{actual_host}:{actual_port}/  （账本：{Path(resolved).expanduser().resolve()}）", flush=True)
    print("按 Ctrl+C 停止服务。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
