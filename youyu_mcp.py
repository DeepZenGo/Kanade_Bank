"""MCP stdio entry point for the same local ledger operations as youyu.py.

By default (--web-ui on-demand / YOUYU_WEB_UI=on-demand), the MCP server runs
against the SQLite WAL database in the background with ZERO Web UI server, open
ports, or HTML rendering overhead. Calling the `web_ui` tool starts/renders the
local Web UI lazily on demand and shuts it down on command or idle timeout.
"""

import argparse
import json
import sqlite3
import sys

from youyu import OPERATIONS, execute, resolve_default_db
from youyu_text import render_web_ui_status
from youyu_web import (
    DEFAULT_ON_DEMAND_IDLE_TIMEOUT,
    DEFAULT_WEB_HOST,
    DEFAULT_WEB_PORT,
    MAX_IDLE_TIMEOUT_SECONDS,
    WEB_UI_MODES,
    OnDemandWebServer,
    get_web_ui_status,
    resolve_web_ui_mode,
    start_background_web_ui,
    stop_web_ui,
)


PROTOCOL_VERSION = "2025-06-18"
LEDGER_TOOLS = (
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
)
WEB_UI_TOOL_NAME = "web_ui"
TOOLS = LEDGER_TOOLS + (WEB_UI_TOOL_NAME,)

WEB_UI_TOOL_SPEC = {
    "name": WEB_UI_TOOL_NAME,
    "description": (
        "Control the optional local-only Web UI on demand (action='status'|'start'|'stop'). "
        "By default the Web UI stays off to save resources while the SQLite ledger runs in the background; "
        "call action='start' only when the user wants charts/visual UI, and action='stop' (or let idle_timeout_seconds expire) to free resources."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "enum": ["status", "start", "stop"],
                "description": "Lifecycle command: status (inspect), start (launch & render on demand), or stop (shut down to save resources).",
            },
            "port": {
                "type": "integer",
                "minimum": 0,
                "maximum": 65535,
                "description": "Optional local port for start (default 8765; 0 picks a free local port).",
            },
            "idle_timeout_seconds": {
                "type": "integer",
                "minimum": 0,
                "maximum": MAX_IDLE_TIMEOUT_SECONDS,
                "description": "Optional idle auto-shutdown seconds for start (default 900s = 15min; 0 stays up until stop).",
            },
            "open_browser": {
                "type": "boolean",
                "description": "Optional: open the local Web UI URL in the system default browser on start (default false).",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "annotations": {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
}


class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def list_tools():
    result = []
    for name in LEDGER_TOOLS:
        operation = OPERATIONS[name]
        result.append({
            "name": name,
            "description": operation["description"],
            "inputSchema": operation["inputSchema"],
            "annotations": {
                "readOnlyHint": operation["readOnly"],
                "destructiveHint": name in ("set_plan", "patch_plan", "correct", "delete", "reconcile", "delete_adjustment", "import_backup", "manage_rules"),
                "idempotentHint": name not in ("delete", "delete_adjustment", "patch_plan", "manage_rules", "smart_record"),
                "openWorldHint": False,
            },
        })
    result.append(WEB_UI_TOOL_SPEC)
    return {"tools": result}


def _execute_web_ui_tool(arguments, web_server, web_ui_mode, db_path=None):
    allowed = {"action", "port", "idle_timeout_seconds", "open_browser"}
    extra = set(arguments.keys()) - allowed
    if extra:
        raise ValueError(f"unknown fields: {', '.join(sorted(extra))}")
    action = arguments.get("action")
    if action not in ("status", "start", "stop"):
        raise ValueError("action must be status, start, or stop")

    if action == "status":
        if any(k in arguments for k in ("port", "idle_timeout_seconds", "open_browser")):
            raise ValueError("port, idle_timeout_seconds, and open_browser are only valid for action='start'")
        info = web_server.status(web_ui_mode=web_ui_mode) if web_server is not None else get_web_ui_status(db_path, web_ui_mode=web_ui_mode)
    elif action == "stop":
        if any(k in arguments for k in ("port", "idle_timeout_seconds", "open_browser")):
            raise ValueError("port, idle_timeout_seconds, and open_browser are only valid for action='start'")
        info = web_server.stop(web_ui_mode=web_ui_mode) if web_server is not None else stop_web_ui(db_path, web_ui_mode=web_ui_mode)
    else:
        port = arguments.get("port")
        idle_timeout = arguments.get("idle_timeout_seconds")
        open_browser = arguments.get("open_browser", False)
        if not isinstance(open_browser, bool):
            raise ValueError("open_browser must be a boolean")
        if web_server is not None:
            info = web_server.start(
                port=port,
                idle_timeout_seconds=idle_timeout,
                open_browser=open_browser,
                web_ui_mode=web_ui_mode,
            )
        else:
            info = start_background_web_ui(
                db_path,
                port=DEFAULT_WEB_PORT if port is None else port,
                idle_timeout_seconds=DEFAULT_ON_DEMAND_IDLE_TIMEOUT if idle_timeout is None else idle_timeout,
                open_browser=open_browser,
                web_ui_mode=web_ui_mode,
            )
    info["summary_text"] = render_web_ui_status(info)
    return info


def call_tool(params, db_path, *, web_server=None, web_ui_mode="on-demand"):
    name = params.get("name")
    if name not in TOOLS:
        raise ProtocolError(-32602, "Unknown ledger tool")
    arguments = params.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ProtocolError(-32602, "Tool arguments must be an object")
    try:
        if name == WEB_UI_TOOL_NAME:
            value = _execute_web_ui_tool(arguments, web_server, web_ui_mode, db_path=db_path)
        else:
            value = execute(name, arguments, db_path)
    except (ValueError, OSError, sqlite3.Error, OverflowError, RuntimeError) as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    structured = value if isinstance(value, dict) else {"result": value}
    return {
        "content": [{"type": "text", "text": json.dumps(structured, ensure_ascii=False, allow_nan=False)}],
        "structuredContent": structured,
        "isError": False,
    }


def error_reply(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def reject_nonfinite(token):
    raise ValueError(f"Invalid JSON number: {token}")


class Session:
    def __init__(
        self,
        db_path,
        *,
        web_ui_mode=None,
        web_host=DEFAULT_WEB_HOST,
        web_port=DEFAULT_WEB_PORT,
        web_idle_timeout=DEFAULT_ON_DEMAND_IDLE_TIMEOUT,
    ):
        self.db_path = db_path
        self.web_ui_mode = resolve_web_ui_mode(web_ui_mode)
        self.web_server = OnDemandWebServer(
            db_path,
            default_host=web_host,
            default_port=web_port,
            default_idle_timeout=web_idle_timeout,
        )
        self.phase = "new"

    def close(self):
        if self.web_server.is_running_in_process():
            self.web_server.stop(web_ui_mode=self.web_ui_mode)

    def dispatch(self, method, params):
        if not isinstance(params, dict):
            raise ProtocolError(-32602, "Expected an object for params")
        if method == "ping":
            return {}
        if method == "initialize":
            if self.phase != "new":
                raise ProtocolError(-32600, "Session already initialized")
            if not isinstance(params.get("protocolVersion"), str):
                raise ProtocolError(-32602, "Expected protocolVersion")
            self.phase = "negotiating"
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "youyu", "version": "3.0"},
                "instructions": "金额以人民币分为单位（1元=100分）。日常口语消费记账首选 smart_record（支持单笔 item 或批量 items，"
                                "自动归一化与二级分类、支持零门槛自动建账，默认返回 compact 回执与分类预算进度）；"
                                "多维消费统计用 stats（支持 today/week/month/last_month/last_7d/last_30d/year/custom，传 include_text=true）；"
                                "查标准分类与已有规则用 categories；用户纠错分类并记住规则可用 correct(..., learn_rule=...) 或 manage_rules；"
                                "查现状用 status，月报用 report，买前试算用 simulate。实际发生的收支才可入账，切勿自行心算金额。"
                                "局部改计划或分类子预算优先用 patch_plan；核对余额差额请用 reconcile（不计入收支），误录可用 delete_adjustment 撤销。"
                                "Web UI 默认按需模式（平时关闭省资源，SQLite 账本在后台正常运行）；仅当用户明确要求打开网页/看图表时调用 "
                                "web_ui(action='start')，看完可调 web_ui(action='stop') 或等待闲置自动关闭。",
            }
        if self.phase != "ready":
            raise ProtocolError(-32002, "Complete initialization first")
        if method == "tools/list":
            if params.get("cursor") is not None:
                raise ProtocolError(-32602, "Unknown cursor")
            return list_tools()
        if method == "tools/call":
            return call_tool(params, self.db_path, web_server=self.web_server, web_ui_mode=self.web_ui_mode)
        raise ProtocolError(-32601, "Method not found")

    def handle(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return error_reply(None, -32600, "Invalid Request")
        method = message.get("method")
        if not isinstance(method, str):
            # The server never issues requests; ignore unsolicited responses.
            if "id" in message and ("result" in message or "error" in message):
                return None
            return error_reply(None, -32600, "Invalid Request")
        if "id" not in message:
            if method == "notifications/initialized" and self.phase == "negotiating":
                self.phase = "ready"
            return None
        request_id = message["id"]
        if type(request_id) not in (int, str):
            return error_reply(None, -32600, "Invalid Request ID")
        try:
            result = self.dispatch(method, message.get("params", {}))
        except ProtocolError as exc:
            return error_reply(request_id, exc.code, str(exc))
        except Exception:
            return error_reply(request_id, -32603, "Internal error")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve(
    db_path,
    *,
    web_ui_mode=None,
    web_host=DEFAULT_WEB_HOST,
    web_port=DEFAULT_WEB_PORT,
    web_idle_timeout=None,
):
    resolved_mode = resolve_web_ui_mode(web_ui_mode)
    effective_idle = (
        (0 if resolved_mode == "eager" else DEFAULT_ON_DEMAND_IDLE_TIMEOUT)
        if web_idle_timeout is None
        else web_idle_timeout
    )
    session = Session(
        db_path,
        web_ui_mode=resolved_mode,
        web_host=web_host,
        web_port=web_port,
        web_idle_timeout=effective_idle,
    )
    try:
        if session.web_ui_mode == "eager":
            try:
                session.web_server.start(
                    idle_timeout_seconds=effective_idle,
                    web_ui_mode="eager",
                    runtime_mode="eager",
                )
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"Warning: eager Web UI failed to start ({exc}); continuing with MCP ledger tools.", file=sys.stderr, flush=True)
        for line in sys.stdin.buffer:
            if not line.strip():
                continue
            try:
                message = json.loads(line.decode("utf-8"), parse_constant=reject_nonfinite)
            except (ValueError, RecursionError):
                reply = error_reply(None, -32700, "Parse error")
            else:
                reply = session.handle(message)
            if reply is not None:
                output = json.dumps(reply, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
                sys.stdout.buffer.write(output.encode("ascii") + b"\n")
                sys.stdout.buffer.flush()
    finally:
        session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="有余本地账本 MCP（stdio）")
    parser.add_argument("--db", default=None, help="SQLite 账本路径（默认读 $YOUYU_DB 或 .youyu/ledger.sqlite3）")
    parser.add_argument(
        "--web-ui",
        dest="web_ui_mode",
        choices=WEB_UI_MODES,
        default=None,
        help="Web UI 启动策略（默认读 $YOUYU_WEB_UI 或 on-demand：平时不启动省资源，收到命令再启动）",
    )
    parser.add_argument("--web-host", default=DEFAULT_WEB_HOST, help="按需 Web UI 监听地址（仅限本机，默认 127.0.0.1）")
    parser.add_argument("--web-port", type=int, default=DEFAULT_WEB_PORT, help="按需 Web UI 端口（默认 8765）")
    parser.add_argument(
        "--web-idle-timeout",
        type=int,
        default=None,
        help="按需 Web UI 闲置自动关闭秒数（on-demand 默认 900 秒，eager 默认 0 即常驻）",
    )
    args = parser.parse_args()
    try:
        serve(
            args.db or resolve_default_db(),
            web_ui_mode=args.web_ui_mode,
            web_host=args.web_host,
            web_port=args.web_port,
            web_idle_timeout=args.web_idle_timeout,
        )
    except BrokenPipeError:
        pass
