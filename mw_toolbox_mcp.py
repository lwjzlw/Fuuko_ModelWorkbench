"""Local stdio MCP adapter for the full ModelWorkbench on-demand toolbox.

Exposes 5 dynamic meta-tools (toolbox_list / toolbox_search / toolbox_describe /
toolbox_doctor / toolbox_call) backed by mw_toolbox.execute() and --oneshot
fresh subprocess execution so any future MW plugin, tool, DSH entry, MCP
extension, or skill becomes usable immediately without restarting the MCP server.

No network listener, desktop switching, or arbitrary command execution.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

PROTOCOL = "2025-06-18"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", PROTOCOL)
MAX_LINE = 200_000 + 16384
DEFAULT_TIMEOUT = 540

INSTRUCTIONS = (
    "这是 ModelWorkbench 通用按需工具箱 MCP（含现有及后续新增的内置工作插件、本机插件、"
    "DSH 兼容工具、工作台 MCP 扩展及技能库）。"
    "用法：先 toolbox_list 或 toolbox_search 查找，再用 toolbox_describe 查看参数，最后用 toolbox_call 调用。"
    "调用涉及项目文件、Git 或项目技能的工具时，请传 workspace 为当前项目的绝对路径。"

)

TOOL_SPECS = [
    {
        "name": "toolbox_list",
        "description": "列出 ModelWorkbench 当前全部工具包及状态；传 pack 时查看该包的完整工具列表与使用说明。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pack": {"type": "string", "description": "可选工具包 id，例如 spreadsheet、bilibili、git"},
                "workspace": {"type": "string", "description": "可选工作区根目录绝对路径"},
                "mode": {"type": "string", "enum": ["read", "full"], "description": "可选工具模式"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "toolbox_search",
        "description": "按中英文关键词搜索 ModelWorkbench 工具、扩展插件与技能目录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词，中英文均可"},
                "workspace": {"type": "string", "description": "可选工作区根目录绝对路径"},
                "mode": {"type": "string", "enum": ["read", "full"], "description": "可选工具模式"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "toolbox_describe",
        "description": "查看 ModelWorkbench 指定工具的完整 JSON 参数 schema（tool），或指定工具包的清单与说明（pack）；两者二选一。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "description": "工具名，例如 table_read、bilibili_search"},
                "pack": {"type": "string", "description": "工具包 id，与 tool 二选一"},
                "workspace": {"type": "string", "description": "可选工作区根目录绝对路径"},
                "mode": {"type": "string", "enum": ["read", "full"], "description": "可选工具模式"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "toolbox_doctor",
        "description": "检查 ModelWorkbench 工具包或指定包的本机就绪状态、开关及不可用原因。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pack": {"type": "string", "description": "可选工具包 id；省略则检查全部"},
                "workspace": {"type": "string", "description": "可选工作区根目录绝对路径"},
                "mode": {"type": "string", "enum": ["read", "full"], "description": "可选工具模式"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "toolbox_call",
        "description": "按 toolbox_describe 返回的 parameters 调用 ModelWorkbench 工具箱里的任意可用工具。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "description": "要调用的工具名"},
                "arguments": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": "工具参数对象；无参数可省略或传 {}",
                },
                "workspace": {"type": "string", "description": "项目工具建议传入当前工作区根目录绝对路径"},
                "mode": {"type": "string", "enum": ["read", "full"], "description": "可选工具模式"},
                "seen_rules": {
                    "type": "array",
                    "description": "当写工具返回 rules_unseen 时，完整读取对应 AGENTS.md 后传回其绝对路径与 SHA-256",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "sha256": {"type": "string"},
                        },
                        "required": ["path", "sha256"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["tool"],
            "additionalProperties": False,
        },
    },
]

TOOL_MAP = {spec["name"]: spec for spec in TOOL_SPECS}


def _non_empty_str(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Field '{field}' must be a non-empty string")
    return value.strip()


def _error_payload(code, message):
    return {"type": "error", "code": code, "error": message}


def _adapt_hints(action, name, result):
    if not isinstance(result, dict):
        return result
    if action == "describe" and name:
        result["call"] = {
            "tool": "toolbox_call",
            "arguments": {
                "tool": name,
                "arguments": "<按 parameters 填写>",
                "workspace": "<当前项目绝对路径（按需）>",
            },
        }
    elif action == "list" and not name:
        result["note"] = (
            "用 toolbox_list(pack=包名) 或 toolbox_describe(pack=包名) 查看工具，"
            "toolbox_describe(tool=工具名) 查看参数，toolbox_call 调用。"
        )
    elif action == "search":
        for skill in result.get("skills", []):
            if isinstance(skill, dict) and isinstance(skill.get("read"), dict) and skill.get("skill"):
                skill["read"] = {
                    "tool": "toolbox_call",
                    "arguments": {
                        "tool": "skill_read",
                        "arguments": {"id": skill["skill"]},
                    },
                }
    return result


def run_once(payload):
    """Execute one ModelWorkbench toolbox operation cleanly and return an envelope dict."""
    if not isinstance(payload, dict):
        return {"ok": False, "code": "arguments", "error": "Payload must be an object"}

    import mw_paths  # noqa: F401
    import mw
    import mw_toolbox
    from native_tools import ToolError

    try:
        action = payload.get("action")
        if action not in ("list", "search", "describe", "doctor", "call"):
            raise ValueError("Invalid toolbox action")
        name = payload.get("name")
        if name is not None and not isinstance(name, str):
            raise ValueError("Invalid toolbox target name")
        workspace = payload.get("workspace")
        if workspace is not None:
            workspace = _non_empty_str(workspace, "workspace")
        mode = payload.get("mode")
        if mode is not None and mode not in ("read", "full"):
            raise ValueError("Invalid mode")
        arguments = payload.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be an object")
        raw_rules = payload.get("seen_rules")
        seen_rule = None
        if raw_rules is not None:
            if not isinstance(raw_rules, list):
                raise ValueError("seen_rules must be an array")
            seen_rule = []
            for entry in raw_rules:
                if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
                    raise ValueError("Each seen_rules item must contain path and sha256")
                seen_rule.append((_non_empty_str(entry["path"], "path"), _non_empty_str(entry["sha256"], "sha256")))

        data_dir = payload.get("data_dir") or mw.default_data_dir()
        options = argparse.Namespace(
            action=action,
            name=name,
            workspace=workspace,
            mode=mode,
            data_dir=None,
            args=json.dumps(arguments, ensure_ascii=False),
            input=None,
            seen_rule=seen_rule,
        )
        with redirect_stdout(sys.stderr):
            result = mw_toolbox.execute(options, data_dir)
        result = _adapt_hints(action, name, result)
        return {"ok": True, "result": result}
    except (ToolError, ValueError, OSError) as exc:
        return {"ok": False, "code": getattr(exc, "code", "arguments"), "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "code": "unavailable", "error": "Workbench tool unavailable: " + type(exc).__name__}


def _build_payload(name, arguments, *, data_dir=None, default_workspace=None, server_mode=None):
    spec = TOOL_MAP[name]
    schema = spec["inputSchema"]
    allowed_keys = set(schema["properties"])
    unknown = set(arguments) - allowed_keys
    if unknown:
        raise ValueError("Unknown argument(s): " + ", ".join(sorted(unknown)))

    requested_mode = arguments.get("mode")
    if requested_mode is not None and requested_mode not in ("read", "full"):
        raise ValueError("Field 'mode' must be 'read' or 'full'")
    if server_mode == "read" and requested_mode == "full":
        return None, _error_payload("mode", "Requested mode exceeds server mode limit")
    effective_mode = requested_mode or server_mode

    workspace = arguments.get("workspace")
    if workspace is not None:
        workspace = _non_empty_str(workspace, "workspace")
    else:
        workspace = default_workspace

    payload = {
        "data_dir": data_dir,
        "workspace": workspace,
        "mode": effective_mode,
    }

    if name == "toolbox_list":
        pack = arguments.get("pack")
        if pack is not None:
            pack = _non_empty_str(pack, "pack")
        payload.update({"action": "list", "name": pack})
    elif name == "toolbox_search":
        if "query" not in arguments:
            raise ValueError("Field 'query' is required")
        query = _non_empty_str(arguments["query"], "query")
        payload.update({"action": "search", "name": query})
    elif name == "toolbox_describe":
        has_tool = "tool" in arguments and arguments["tool"] is not None
        has_pack = "pack" in arguments and arguments["pack"] is not None
        if has_tool == has_pack:
            raise ValueError("Provide exactly one of 'tool' or 'pack'")
        if has_tool:
            payload.update({"action": "describe", "name": _non_empty_str(arguments["tool"], "tool")})
        else:
            payload.update({"action": "list", "name": _non_empty_str(arguments["pack"], "pack")})
    elif name == "toolbox_doctor":
        pack = arguments.get("pack")
        if pack is not None:
            pack = _non_empty_str(pack, "pack")
        payload.update({"action": "doctor", "name": pack})
    elif name == "toolbox_call":
        if "tool" not in arguments:
            raise ValueError("Field 'tool' is required")
        tool_name = _non_empty_str(arguments["tool"], "tool")
        tool_args = arguments.get("arguments")
        if tool_args is None:
            tool_args = {}
        if not isinstance(tool_args, dict):
            raise ValueError("Field 'arguments' must be an object")
        seen_rules = arguments.get("seen_rules")
        if seen_rules is not None:
            if not isinstance(seen_rules, list):
                raise ValueError("Field 'seen_rules' must be an array")
            for item in seen_rules:
                if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
                    raise ValueError("Each 'seen_rules' item must contain path and sha256")
                _non_empty_str(item["path"], "path")
                _non_empty_str(item["sha256"], "sha256")
        payload.update({
            "action": "call",
            "name": tool_name,
            "arguments": tool_args,
            "seen_rules": seen_rules,
        })
    return payload, None


def _format_success(result):
    content = []
    images = None
    if isinstance(result, dict) and isinstance(result.get("images"), list) and result["images"]:
        result = copy.deepcopy(result)
        images = result.pop("images")
        result["images_attached"] = [
            {"label": img.get("label", ""), "mime": img.get("mime", "")}
            for img in images
            if isinstance(img, dict)
        ]
        if isinstance(result.get("result"), dict):
            result["result"]["note"] = "图像已作为 MCP image 内容块附在响应中。"
    content.append({"type": "text", "text": json.dumps(result, ensure_ascii=False)})
    if images:
        for img in images:
            if isinstance(img, dict) and isinstance(img.get("data"), str) and isinstance(img.get("mime"), str):
                content.append({"type": "image", "data": img["data"], "mimeType": img["mime"]})
    return {"content": content, "isError": False}


def _format_error(code, message):
    return {
        "content": [{"type": "text", "text": json.dumps(_error_payload(code, message), ensure_ascii=False)}],
        "isError": True,
    }


class Server:
    def __init__(self, *, data_dir=None, workspace=None, mode=None, fresh=True, timeout=DEFAULT_TIMEOUT):
        self.data_dir = str(data_dir) if data_dir is not None else None
        self.workspace = workspace
        self.mode = mode
        self.fresh = fresh
        self.timeout = timeout
        self.initialized = False

    def execute(self, payload):
        if not self.fresh:
            return run_once(payload)
        raw_input = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(raw_input) > MAX_LINE:
            return {"ok": False, "code": "arguments", "error": "Tool payload exceeds size limit"}
        try:
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()), "--oneshot"],
                input=raw_input,
                capture_output=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": "timeout", "error": f"Workbench tool timed out after {self.timeout}s"}
        except OSError as exc:
            return {"ok": False, "code": "unavailable", "error": "Workbench tool process failed: " + type(exc).__name__}
        text = proc.stdout.decode("utf-8", "replace").strip()
        if not text:
            return {"ok": False, "code": "unavailable", "error": "Workbench tool process returned empty response"}
        try:
            envelope = json.loads(text)
        except ValueError:
            return {"ok": False, "code": "unavailable", "error": "Workbench tool process returned invalid JSON"}
        if not isinstance(envelope, dict) or "ok" not in envelope:
            return {"ok": False, "code": "unavailable", "error": "Workbench tool process returned malformed envelope"}
        return envelope

    def dispatch(self, method, params):
        if method == "initialize":
            self.initialized = True
            version = params.get("protocolVersion")
            return {
                "protocolVersion": version if version in SUPPORTED_PROTOCOLS else PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "model-workbench-toolbox", "version": "1.0.0"},
                "instructions": INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if not self.initialized:
            raise ValueError("MCP initialize is required")
        if method == "tools/list":
            return {"tools": copy.deepcopy(TOOL_SPECS)}
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if name not in TOOL_MAP or not isinstance(arguments, dict):
                raise ValueError("Only registered toolbox meta-tools and object arguments are accepted")
            try:
                payload, mode_error = _build_payload(
                    name,
                    arguments,
                    data_dir=self.data_dir,
                    default_workspace=self.workspace,
                    server_mode=self.mode,
                )
            except ValueError as exc:
                return _format_error("arguments", str(exc))
            if mode_error is not None:
                return _format_error(mode_error["code"], mode_error["error"])
            envelope = self.execute(payload)
            if not envelope.get("ok"):
                return _format_error(envelope.get("code", "unavailable"), envelope.get("error", "Tool execution failed"))
            return _format_success(envelope.get("result"))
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
            output.write((json.dumps(reply) + "\n").encode("utf-8"))
            output.flush()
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


def _main_oneshot():
    raw = sys.stdin.buffer.read(MAX_LINE + 1)
    if len(raw) > MAX_LINE:
        envelope = {"ok": False, "code": "arguments", "error": "Input payload too large"}
    else:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            envelope = {"ok": False, "code": "arguments", "error": "Invalid JSON payload"}
        else:
            orig_fd = None
            saved_stdout = sys.stdout
            try:
                orig_fd = os.dup(1)
                os.dup2(2, 1)
                sys.stdout = sys.stderr
            except OSError:
                orig_fd = None
            try:
                envelope = run_once(payload)
            finally:
                sys.stdout = saved_stdout
                if orig_fd is not None:
                    try:
                        os.dup2(orig_fd, 1)
                    finally:
                        os.close(orig_fd)
    sys.stdout.buffer.write((json.dumps(envelope, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", help="Default workspace when omitted per call; MW tasks stay bound")
    parser.add_argument("--mode", choices=("read", "full"), help="Maximum allowed mode ceiling")
    parser.add_argument("--in-process", action="store_true", help="Run toolbox calls in-process instead of --oneshot")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="Subprocess timeout in seconds")
    parser.add_argument("--oneshot", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.oneshot:
        return _main_oneshot()
    return serve(
        Server(workspace=args.workspace, mode=args.mode, fresh=not args.in_process, timeout=args.timeout),
        sys.stdin.buffer,
        sys.stdout.buffer,
    )


if __name__ == "__main__":
    raise SystemExit(main())
