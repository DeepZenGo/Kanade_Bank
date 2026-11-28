"""MCP stdio entry point for the same local ledger operations as youyu.py."""

import argparse
import json
import sqlite3
import sys

from youyu import OPERATIONS, execute, resolve_default_db


PROTOCOL_VERSION = "2025-06-18"
TOOLS = (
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
)


class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def list_tools():
    result = []
    for name in TOOLS:
        operation = OPERATIONS[name]
        result.append({
            "name": name,
            "description": operation["description"],
            "inputSchema": operation["inputSchema"],
            "annotations": {
                "readOnlyHint": operation["readOnly"],
                "destructiveHint": name in ("set_plan", "patch_plan", "correct", "delete", "reconcile", "delete_adjustment", "import_backup"),
                "idempotentHint": name not in ("delete", "delete_adjustment", "patch_plan"),
                "openWorldHint": False,
            },
        })
    return {"tools": result}


def call_tool(params, db_path):
    name = params.get("name")
    if name not in TOOLS:
        raise ProtocolError(-32602, "Unknown ledger tool")
    arguments = params.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ProtocolError(-32602, "Tool arguments must be an object")
    try:
        value = execute(name, arguments, db_path)
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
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
    def __init__(self, db_path):
        self.db_path = db_path
        self.phase = "new"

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
                "serverInfo": {"name": "youyu", "version": "2.1"},
                "instructions": "金额以人民币分为单位（1元=100分）。查现状用 status，月报用 report（可传 include_text=true），"
                                "买前试算用 simulate（可传 include_text=true）。实际发生的收支才可调用 record 或 record_batch，"
                                "建议传 receipt_mode='compact' 获取后端精确计算的回执与 summary_text，切勿自行心算金额。"
                                "局部改计划优先用 patch_plan；核对余额差额请用 reconcile（不计入收支），误录可用 delete_adjustment 撤销。",
            }
        if self.phase != "ready":
            raise ProtocolError(-32002, "Complete initialization first")
        if method == "tools/list":
            if params.get("cursor") is not None:
                raise ProtocolError(-32602, "Unknown cursor")
            return list_tools()
        if method == "tools/call":
            return call_tool(params, self.db_path)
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


def serve(db_path):
    session = Session(db_path)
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="有余本地账本 MCP（stdio）")
    parser.add_argument("--db", default=None, help="SQLite 账本路径（默认读 $YOUYU_DB 或 .youyu/ledger.sqlite3）")
    try:
        serve(parser.parse_args().db or resolve_default_db())
    except BrokenPipeError:
        pass
