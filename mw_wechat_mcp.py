"""Local stdio MCP adapter for the existing, permission-checked WeChat toolbox.

Launch as a configured MCP server, not from a CLI's isolated run_command.
No network listener, desktop switching, or arbitrary command execution.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
import sys

import mw
import mw_toolbox

TOOLS = ("wechat_status", "wechat_sessions", "wechat_export")
PROTOCOL = "2025-06-18"
MAX_LINE = mw_toolbox.MAX_INPUT + 4096


class Server:
    def __init__(self, *, data_dir=None, workspace=None, mode=None):
        self.data_dir = data_dir or mw.default_data_dir()
        self.workspace, self.mode = workspace, mode
        self.initialized = False

    def execute(self, action, name, arguments=None):
        options = argparse.Namespace(action=action, name=name, workspace=self.workspace,
            mode=self.mode, data_dir=None, args=json.dumps(arguments or {}, ensure_ascii=False),
            input=None, seen_rule=None)
        # Library output must not corrupt the JSON-RPC channel. Tool results
        # are serialized exactly once below, never copied into diagnostic logs.
        with redirect_stdout(sys.stderr):
            return mw_toolbox.execute(options, self.data_dir)

    def dispatch(self, method, params):
        if method == "initialize":
            self.initialized = True
            version = params.get("protocolVersion")
            return {"protocolVersion": version if version in ("2024-11-05", "2025-03-26", PROTOCOL) else PROTOCOL,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "model-workbench-wechat", "version": "1.0.0"},
                    "instructions": "微信缓存优先；缺记录时由本机工具读取已登录客户端。请直接调用这些 MCP 工具。"}
        if method == "ping":
            return {}
        if not self.initialized:
            raise ValueError("MCP initialize is required")
        if method == "tools/list":
            tools = []
            for name in TOOLS:
                try:
                    description = self.execute("describe", name)
                except Exception as exc:
                    from native_tools import ToolError
                    if isinstance(exc, ToolError) and exc.code in ("toolbox_unknown", "mode"):
                        continue
                    raise
                tools.append({"name": name,
                    "description": description["description"] + " " + description.get("guide", ""),
                    "inputSchema": description["parameters"]})
            return {"tools": tools}
        if method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments", {})
            if name not in TOOLS or not isinstance(arguments, dict):
                raise ValueError("Only the registered WeChat tools and object arguments are accepted")
            try:
                result = self.execute("call", name, arguments)
            except Exception as exc:
                from native_tools import ToolError
                if not isinstance(exc, (ToolError, ValueError, OSError)):
                    raise
                result = {"type": "error", "code": getattr(exc, "code", "arguments"), "error": str(exc)}
                return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": True}
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False}
        raise LookupError("Method not found")

    def handle(self, request):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        if "id" not in request:
            return None  # Client notifications never receive a response.
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise ValueError("Object params required")
            reply["result"] = self.dispatch(request["method"], params)
        except LookupError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except ValueError as exc:
            reply["error"] = {"code": -32602, "message": str(exc)}
        except Exception as exc:
            # Do not return tracebacks or private data from unexpected errors.
            reply["error"] = {"code": -32603, "message": "Workbench tool unavailable: " + type(exc).__name__}
        return reply


def serve(server, source, output):
    while raw := source.readline(MAX_LINE + 1):
        if len(raw) > MAX_LINE:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request too large"}}
            output.write((json.dumps(reply) + "\n").encode("utf-8")); output.flush()
            return 1
        try:
            request = json.loads(raw.decode("utf-8"))
            reply = server.handle(request)
        except (UnicodeError, ValueError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if reply is not None:
            output.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
            output.flush()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", help="Standalone CLI workspace; MW tasks inherit their bound context")
    parser.add_argument("--mode", choices=("read", "full"), help="Cannot raise the inherited MW mode")
    args = parser.parse_args()
    return serve(Server(workspace=args.workspace, mode=args.mode), sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    raise SystemExit(main())
