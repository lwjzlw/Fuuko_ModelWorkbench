"""DSH (deepseek-harness) plugin compatibility checker and pure-tool bridge client.

Baseline: deepseek-harness f3803c96974ad4a94195fb97e5c637e9c2a3afe3 (0.2.2-alpha.2).

Scope (first explicit subset, see docs/DSH_COMPATIBILITY.md):
- ``inspect_package(dir)`` statically classifies one explicitly given package
  directory into ``skill_static`` / ``standalone_mcp_cli`` / ``pure_tool`` /
  ``deep_host`` / ``unknown`` and reports dependencies, entry, version and the
  host interfaces it uses. Nothing is executed. Anything not positively
  recognised is ``unknown``, never ``supported``.
- ``skill_manifest(dir)`` lists SKILL.md resources for a separate loader; it
  does not load or inject skill text.
- ``BridgeClient`` runs ``dsh_bridge/bridge.mjs`` (Node >= 22.6 with type
  stripping) to load a pure-tool plugin whose only service is ``tools`` and
  exposes describe/call/cancel with structured errors, output cap, timeouts
  and process cleanup. It is not a Cordis host.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

DSH_BASELINE = "f3803c96974ad4a94195fb97e5c637e9c2a3afe3"
DSH_BASELINE_VERSION = "0.2.2-alpha.2"
BRIDGE_DIR = Path(__file__).resolve().parents[2] / "dsh_bridge"
BRIDGE_ENTRY = BRIDGE_DIR / "bridge.mjs"

# Services the bridge provides. Everything else is a host service.
BRIDGE_SERVICES = frozenset({"tools"})
# Runtime modules the bridge maps to local shims.
BRIDGE_RUNTIME_MODULES = frozenset({"@deepseek-ai/cordis", "@deepseek-ai/dsh-tools"})
# Host modules the bridge resolves to a *refusing* stand-in: importing works, but
# constructing a Remote service throws unsupported_host_api. Whether the plugin
# degrades gracefully can only be shown by a real bridge load, never statically.
BRIDGE_REFUSING_MODULES = frozenset({"@deepseek-ai/dsh-typert-protocol"})
# ctx members provided by the bridge besides services.
BRIDGE_CTX_MEMBERS = frozenset({"effect", "logger", "name"})
# Services that signal deep host coupling (session, scheduling, memory, UI ...).
DEEP_HOST_SERVICES = frozenset({
    "agents", "agent", "sessionProjections", "session", "systemPrompt", "llm", "jobs",
    "userQuestions", "workingDirectory", "browserUse", "subagents", "schedule", "storage",
    "credentials", "settings", "webserver", "compaction", "fs", "shell", "sandbox",
    "terminal", "workflow", "goal", "skills",
})
MCP_MARKERS = ("mountSessionMcp", "@modelcontextprotocol/", "mcp-client", "McpServer")
MCP_DEP_RE = re.compile(r"(^|/)(mcp|.*-mcp|mcp-.*)$")
MAX_SOURCE_BYTES = 512 * 1024

_IMPORT_RE = re.compile(
    r"^\s*(import|export)\s+(?:(?P<type>type\s+)?(?P<clause>[^'\";=]*?)\s+from\s+|(?=['\"]))['\"](?P<spec>[^'\"]+)['\"]",
    re.M,
)
_DYNAMIC_IMPORT_RE = re.compile(r"\bimport\s*\(\s*['\"]([^'\"]+)['\"]\s*\)|import\.meta\.resolve\(\s*['\"]([^'\"]+)['\"]")
_INJECT_ARRAY_RE = re.compile(r"(?:export\s+const\s+inject|static\s+inject|\binject)\s*[:=]\s*\[(?P<body>[^\]]*)\]")
_NAME_RE = re.compile(r"export\s+const\s+name\s*=\s*['\"]([^'\"]+)['\"]")
_STR_RE = re.compile(r"['\"]([^'\"]+)['\"]")
_CTX_USE_RE = re.compile(r"\bctx\.([A-Za-z_][A-Za-z0-9_]*)")


def _read_text(path: Path) -> str:
    with open(path, "rb") as fh:
        data = fh.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError(f"{path.name} exceeds {MAX_SOURCE_BYTES} bytes")
    return data.decode("utf-8", errors="replace")


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def _entry_candidates(pkg: dict, root: Path) -> list[Path]:
    out = []
    for rel in ("src/index.ts", "src/index.mts", "src/index.js", "src/index.mjs", "index.ts", "index.mjs", "index.js"):
        out.append(root / rel)
    main = pkg.get("main")
    if isinstance(main, str):
        out.append(root / main)
    return out


def _resolve_inside(root: Path, candidate: Path) -> Path | None:
    try:
        real = candidate.resolve()
        real.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return real if real.is_file() else None


def parse_imports(src: str) -> list[dict]:
    """Return ``[{spec, type_only}]`` for static import/export-from statements."""
    rows = []
    for m in _IMPORT_RE.finditer(_strip_comments(src)):
        clause = (m.group("clause") or "").strip()
        type_only = bool(m.group("type"))
        if not type_only and clause.startswith("{") and clause.endswith("}"):
            inner = [p.strip() for p in clause[1:-1].split(",") if p.strip()]
            type_only = bool(inner) and all(p.startswith("type ") for p in inner)
        rows.append({"spec": m.group("spec"), "type_only": type_only})
    for m in _DYNAMIC_IMPORT_RE.finditer(_strip_comments(src)):
        rows.append({"spec": m.group(1) or m.group(2), "type_only": False, "dynamic": True})
    return rows


def parse_inject(src: str) -> list[str] | None:
    m = _INJECT_ARRAY_RE.search(_strip_comments(src))
    if not m:
        return None
    return _STR_RE.findall(m.group("body"))


def _package_name(spec: str) -> str:
    if spec.startswith("node:") or spec.startswith(".") or spec.startswith("/"):
        return spec
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") and len(parts) > 1 else parts[0]


def skill_manifest(package_dir: str | os.PathLike) -> list[dict]:
    """List SKILL.md resources (name, description, relative path, sha-less size). Import only."""
    root = Path(package_dir)
    rows = []
    for path in sorted(root.rglob("SKILL.md")):
        if "node_modules" in path.parts:
            continue
        try:
            text = _read_text(path)
        except (OSError, ValueError) as exc:
            rows.append({"path": path.relative_to(root).as_posix(), "error": str(exc)})
            continue
        fm = re.match(r"^---\r?\n(.*?)\r?\n---", text, re.S)
        meta = {}
        if fm:
            for line in fm.group(1).splitlines():
                k, sep, v = line.partition(":")
                if sep and not line.startswith((" ", "\t")):
                    meta[k.strip()] = v.strip().strip("'\"")
        rows.append({
            "name": meta.get("name") or path.parent.name,
            "description": meta.get("description", ""),
            "path": path.relative_to(root).as_posix(),
            "bytes": path.stat().st_size,
            "has_frontmatter": bool(fm),
            "status": "import_only",
        })
    return rows


def inspect_package(package_dir: str | os.PathLike) -> dict:
    """Statically classify one DSH package directory. Never executes plugin code."""
    root = Path(package_dir)
    report: dict = {
        "baseline": DSH_BASELINE,
        "package_dir": str(root),
        "category": "unknown",
        "status": "unknown",
        "analysis": "static_entry_scan",
        "runtime_verified": False,
        "reasons": [],
    }
    pkg_path = root / "package.json"
    if not pkg_path.is_file():
        report["reasons"].append("package.json not found")
        return report
    try:
        pkg = json.loads(_read_text(pkg_path))
    except (ValueError, OSError) as exc:
        report["reasons"].append(f"package.json unreadable: {exc}")
        return report
    if not isinstance(pkg, dict):
        report["reasons"].append("package.json is not an object")
        return report
    deps = {**(pkg.get("dependencies") or {})}
    peers = {**(pkg.get("peerDependencies") or {})}
    report.update({
        "package": pkg.get("name"),
        "version": pkg.get("version"),
        "license": pkg.get("license"),
        "dependencies": deps,
        "peer_dependencies": peers,
        "has_install_scripts": any(k in (pkg.get("scripts") or {}) for k in ("preinstall", "install", "postinstall")),
    })
    if pkg.get("version") and pkg.get("version") != DSH_BASELINE_VERSION and str(pkg.get("name", "")).startswith("@deepseek-ai/"):
        report["reasons"].append(f"version {pkg.get('version')} differs from baseline {DSH_BASELINE_VERSION}")

    skills = skill_manifest(root)
    report["skills"] = skills

    entry = None
    for cand in _entry_candidates(pkg, root):
        entry = _resolve_inside(root, cand)
        if entry:
            break
    report["entry"] = entry.relative_to(root.resolve()).as_posix() if entry else None
    if entry is None:
        if skills:
            report.update(category="skill_static", status="import_only")
            report["reasons"].append("SKILL.md resources without a code entry")
        else:
            report["reasons"].append("no recognised source entry")
        return report
    try:
        src = _read_text(entry)
    except (OSError, ValueError) as exc:
        report["reasons"].append(f"entry unreadable: {exc}")
        return report

    imports = parse_imports(src)
    inject = parse_inject(src)
    ctx_uses = sorted(set(_CTX_USE_RE.findall(_strip_comments(src))))
    runtime_pkgs = sorted({_package_name(i["spec"]) for i in imports if not i["type_only"]
                           and not i["spec"].startswith((".", "node:"))})
    type_pkgs = sorted({_package_name(i["spec"]) for i in imports if i["type_only"]} - set(runtime_pkgs))
    has_apply = bool(re.search(r"export\s+(async\s+)?function\s+apply\b|\bapply\s*\(\s*ctx", src))
    has_class_service = bool(re.search(r"extends\s+Service\b", src))
    registers_tool = "ctx.tools.register" in src
    uses_mcp = any(m in src for m in MCP_MARKERS) or any(MCP_DEP_RE.search(d) for d in deps)
    report.update({
        "plugin_name": (_NAME_RE.search(src) or [None, None])[1] if _NAME_RE.search(src) else None,
        "inject": inject,
        "ctx_uses": ctx_uses,
        "runtime_imports": runtime_pkgs,
        "type_only_imports": type_pkgs,
        "has_apply": has_apply,
        "registers_tools": registers_tool,
    })

    host_runtime = [p for p in runtime_pkgs if p.startswith("@deepseek-ai/")
                    and p not in BRIDGE_RUNTIME_MODULES and p not in BRIDGE_REFUSING_MODULES]
    refusing = [p for p in runtime_pkgs if p in BRIDGE_REFUSING_MODULES]
    third_party = [p for p in runtime_pkgs if not p.startswith("@deepseek-ai/")]
    services = set(inject or [])
    ctx_extra = sorted(set(ctx_uses) - BRIDGE_SERVICES - BRIDGE_CTX_MEMBERS)
    report["unsupported_services"] = sorted(services - BRIDGE_SERVICES)
    report["unsupported_runtime_imports"] = host_runtime
    report["refused_host_imports"] = refusing
    report["third_party_runtime_imports"] = third_party
    report["unsupported_ctx_uses"] = ctx_extra

    if not has_apply and not has_class_service:
        if skills:
            report.update(category="skill_static", status="import_only")
            report["reasons"].append("SKILL.md resources; entry exports no apply()")
        else:
            report["reasons"].append("entry exports no recognised apply(ctx)")
        return report
    if has_class_service:
        report.update(category="deep_host", status="unsupported")
        report["reasons"].append("class-form Cordis Service provider")
        return report
    if inject is None:
        report["reasons"].append("inject declaration not statically recognised")
        return report

    if uses_mcp:
        report["category"] = "standalone_mcp_cli"
        mcp_deps = {d: v for d, v in deps.items() if MCP_DEP_RE.search(d)}
        report["mcp_wrap_hint"] = {
            "upstream_servers": mcp_deps,
            "note": "Run the pinned upstream MCP server through the workbench MCP extension instead of the DSH host mount.",
        }
        report["status"] = "unsupported"
        report["reasons"].append("mounts an MCP server through DSH host services; wrap the upstream server directly")
        return report
    if "skills" in services and not registers_tool:
        report.update(category="skill_static", status="import_only" if skills else "unknown")
        report["reasons"].append("registers a skill provider; only SKILL.md resources can be imported")
        if any(s in services for s in services - {"skills"}):
            report["reasons"].append("other services: " + ", ".join(sorted(services - {"skills"})))
        return report
    if not registers_tool:
        report.update(category="deep_host", status="unsupported")
        report["reasons"].append("hook/service plugin without tool registration")
        return report

    blockers = []
    if report["unsupported_services"]:
        blockers.append("needs services: " + ", ".join(report["unsupported_services"]))
    if host_runtime:
        blockers.append("runtime imports host modules: " + ", ".join(host_runtime))
    if ctx_extra:
        blockers.append("uses ctx." + ", ctx.".join(ctx_extra))
    if "exec.agent" in src:
        blockers.append("reads exec.agent (session-owning agent)")
    if blockers:
        deep = bool(services & DEEP_HOST_SERVICES) or "exec.agent" in src
        report["category"] = "deep_host" if deep else "pure_tool"
        report["status"] = "unsupported"
        report["reasons"].extend(blockers)
        return report
    report["category"] = "pure_tool"
    if third_party:
        report["status"] = "unknown"
        report["reasons"].append("third-party runtime deps must be installed and reviewed first: " + ", ".join(third_party))
        return report
    # Static scan only (entry file + regex). Aliases, relative modules, dynamic
    # property access or computed imports can be missed, so this is never a
    # compatibility claim. Real describe/call evidence is recorded separately.
    report["status"] = "static_candidate"
    report["reasons"].append("entry only uses ctx.tools/defineTool per static scan; needs reviewed bridge load + describe/call verification")
    if refusing:
        report["reasons"].append("imports host modules the bridge refuses at use (" + ", ".join(refusing)
                                 + "); works only if the plugin degrades when they throw unsupported_host_api")
    relative = sorted({i["spec"] for i in imports if i["spec"].startswith(".")})
    if relative:
        report["reasons"].append("relative modules not scanned: " + ", ".join(relative))
    return report


# --------------------------------------------------------------------------- bridge


class BridgeError(RuntimeError):
    def __init__(self, code: str, message: str, *, stopped: bool | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.stopped = stopped


def find_node() -> str | None:
    return shutil.which("node")


def file_sha256(path: str | os.PathLike) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class _ProcessTree:
    """Owns the bridge process and every descendant it spawns.

    Windows: the bridge is assigned to a Job Object with KILL_ON_JOB_CLOSE, so
    terminating the job (or closing the last handle, e.g. host crash) kills all
    descendants, including child_process grandchildren. A process assigned
    before it can spawn children is guaranteed in-job because the bridge is
    started suspended-equivalent: it does nothing but wait on stdin until the
    host sends ``load``, and assignment happens before that first write.
    POSIX: the bridge leads a new session; killpg reaches its process group.
    """

    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.job = None
        if os.name == "nt":
            self.job = self._create_job(proc.pid)
        if os.name == "nt" and self.job is None:
            raise BridgeError("job_object_failed", "could not confine bridge in a Job Object")

    @staticmethod
    def _create_job(pid: int):
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(wintypes.HANDLE(job))
            return None
        hproc = k32.OpenProcess(0x0001 | 0x0100, False, pid)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
        ok = bool(hproc) and bool(k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(hproc)))
        if hproc:
            k32.CloseHandle(wintypes.HANDLE(hproc))
        if not ok:
            k32.CloseHandle(wintypes.HANDLE(job))
            return None
        return job

    def kill_tree(self):
        if os.name == "nt":
            if self.job is not None:
                import ctypes
                from ctypes import wintypes
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.TerminateJobObject(wintypes.HANDLE(self.job), 137)
                k32.CloseHandle(wintypes.HANDLE(self.job))
                self.job = None
        else:
            import signal
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        if self.proc.poll() is None:
            self.proc.kill()


class BridgeClient:
    """Drive one bridge process for one explicitly reviewed plugin entry.

    Experimental. ``load`` requires the SHA-256 of the reviewed entry file;
    directories, package names and unpinned files are refused. Host-side
    waits are bounded; a call whose stop is not confirmed poisons the client,
    which then terminates the whole owned process tree and refuses reuse.
    """

    MAX_LINE_BYTES = 4 * 1024 * 1024

    def __init__(self, node: str | None = None, *, max_output_bytes: int = 65536,
                 default_timeout_ms: int = 30000, stop_grace_ms: int = 500, start_timeout: float = 15.0,
                 net_mode: str = "live", net_fixtures: str | os.PathLike | None = None):
        """``net_mode``: ``live`` (real fetch, logged per call), ``fixture`` (only
        responses from the ``net_fixtures`` JSON file, no real network, no fallback)
        or ``deny``. Each call result carries ``network`` with every request made."""
        if net_mode not in ("live", "fixture", "deny"):
            raise BridgeError("bad_request", f"unknown net_mode {net_mode}")
        if net_mode == "fixture" and not (net_fixtures and Path(net_fixtures).is_file()):
            raise BridgeError("bad_request", "net_mode=fixture needs an existing net_fixtures file")
        self.node = node or find_node()
        if not self.node:
            raise BridgeError("node_missing", "node executable not found")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "PATHEXT") if k in os.environ}
        env["MW_DSH_MAX_OUTPUT_BYTES"] = str(int(max_output_bytes))
        env["MW_DSH_DEFAULT_TIMEOUT_MS"] = str(int(default_timeout_ms))
        env["MW_DSH_STOP_GRACE_MS"] = str(int(stop_grace_ms))
        env["MW_DSH_NET_MODE"] = net_mode
        if net_fixtures:
            env["MW_DSH_NET_FIXTURES"] = str(Path(net_fixtures).resolve())
        self.stop_grace = stop_grace_ms / 1000
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(
            [self.node, "--no-warnings", str(BRIDGE_ENTRY)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(BRIDGE_DIR), env=env, **kwargs,
        )
        try:
            self.tree = _ProcessTree(self.proc)
        except BridgeError:
            self.proc.kill()
            self.proc.wait(5)
            raise
        self.poisoned: str | None = None
        self._next = 1
        self._lock = threading.Lock()
        self._pending: dict = {}
        self._orphans: "queue.Queue[dict]" = queue.Queue(256)
        self._stderr: list[str] = []
        self._ready = threading.Event()
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        if not self._ready.wait(start_timeout):
            self.terminate("bridge did not become ready")
            raise BridgeError("start_failed", "bridge did not become ready: " + "".join(self._stderr)[-500:])

    def _read_stdout(self):
        while True:
            raw = self.proc.stdout.readline(self.MAX_LINE_BYTES + 1)
            if not raw:
                break
            if len(raw) > self.MAX_LINE_BYTES and not raw.endswith(b"\n"):
                self.poisoned = "bridge emitted an oversized protocol line"
                self.tree.kill_tree()
                break
            try:
                msg = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if msg.get("id") is None:
                if (msg.get("result") or {}).get("ready"):
                    self._ready.set()
                else:
                    try:
                        self._orphans.put_nowait(msg)
                    except queue.Full:
                        pass
                continue
            with self._lock:
                slot = self._pending.pop(msg["id"], None)
            if slot is not None:
                slot.put(msg)
        with self._lock:
            for slot in self._pending.values():
                slot.put({"ok": False, "error": {"code": "bridge_exited", "message": self.poisoned or "bridge process exited"}})
            self._pending.clear()

    def _read_stderr(self):
        for raw in iter(lambda: self.proc.stderr.read1(4096), b""):
            if sum(len(s) for s in self._stderr) < 16384:
                self._stderr.append(raw.decode("utf-8", errors="replace"))

    def _send(self, payload: dict) -> "queue.Queue":
        if self.poisoned:
            raise BridgeError("bridge_poisoned", self.poisoned)
        with self._lock:
            rid = self._next
            self._next += 1
            slot: "queue.Queue" = queue.Queue(1)
            self._pending[rid] = slot
        payload = {"id": rid, **payload}
        try:
            self.proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            with self._lock:
                self._pending.pop(rid, None)
            raise BridgeError("bridge_exited", str(exc)) from exc
        slot.rid = rid  # type: ignore[attr-defined]
        return slot

    def _wait(self, slot, timeout: float):
        try:
            msg = slot.get(timeout=timeout)
        except queue.Empty:
            # The bridge itself is wedged: we cannot know what still runs, so kill everything we own.
            self.terminate(f"no reply to request {getattr(slot, 'rid', '?')} within {timeout}s")
            raise BridgeError("host_timeout", f"no reply within {timeout}s; process tree terminated", stopped=True) from None
        if not msg.get("ok"):
            err = msg.get("error") or {}
            code = err.get("code", "unknown")
            stopped = False if err.get("stopped") is False else None
            if code in ("cancelled", "timeout", "stop_unconfirmed"):
                # A settled execute() does not prove that child processes or timers it
                # started are gone. Conservative policy: terminate the whole owned Job
                # tree; the client is then not reusable. Only after that is stopped=True.
                self.terminate(f"{code}: {err.get('message', '')}")
                stopped = self.proc.poll() is not None
                err["message"] = err.get("message", "") + (
                    " (owned process tree terminated; bridge not reusable)" if stopped
                    else " (tree termination NOT confirmed; treat as still running)")
            raise BridgeError(code, err.get("message", ""), stopped=stopped)
        return msg.get("result")

    def request(self, op: str, timeout: float = 30.0, **fields):
        return self._wait(self._send({"op": op, **fields}), timeout)

    def load(self, path: str | os.PathLike, expected_sha256: str, config: dict | None = None, timeout: float = 30.0):
        """Load one reviewed entry file. Refuses directories, package specifiers and hash mismatch."""
        p = Path(path)
        if not p.is_file():
            raise BridgeError("entry_not_file", f"{p} is not a reviewed entry file")
        if not isinstance(expected_sha256, str) or file_sha256(p) != expected_sha256.lower():
            raise BridgeError("entry_not_reviewed", f"{p.name} does not match the reviewed sha256")
        return self.request("load", timeout, path=str(p.resolve()), config=config or {})

    def describe(self):
        return self.request("describe", 10.0)

    def status(self):
        return self.request("status", 10.0)

    def call(self, name: str, arguments: dict, timeout_ms: int = 30000):
        return self.wait(self.start_call(name, arguments, timeout_ms), timeout_ms / 1000 + self.stop_grace + 5)

    def start_call(self, name: str, arguments: dict, timeout_ms: int = 30000):
        return self._send({"op": "call", "name": name, "arguments": arguments, "timeout_ms": timeout_ms})

    def cancel(self, slot) -> dict:
        """Request cancellation. The call's own reply (via ``wait``) says whether it stopped."""
        return self.request("cancel", 10.0, target=slot.rid)

    def wait(self, slot, timeout: float = 35.0):
        return self._wait(slot, timeout)

    def terminate(self, reason: str):
        self.poisoned = self.poisoned or reason
        self.tree.kill_tree()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            pass

    def close(self, grace: float = 3.0) -> int | None:
        if self.proc.poll() is None and not self.poisoned:
            try:
                self._send({"op": "shutdown"})
            except BridgeError:
                pass
            try:
                self.proc.wait(grace)
            except subprocess.TimeoutExpired:
                pass
        # Always end by tearing down the owned tree: the bridge may have exited
        # while plugin-spawned descendants are still alive.
        self.tree.kill_tree()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            pass
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        return self.proc.returncode

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def compat_report(package_dirs: list[str | os.PathLike]) -> list[dict]:
    return [inspect_package(p) for p in package_dirs]
