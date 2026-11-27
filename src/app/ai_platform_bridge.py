"""Pinned AIPlatform bootstrap, distributed unchanged to application roots.

Development: sibling AIPlatform source tree. Release: vendor/ai_platform.
No environment or working-directory lookup; a broken vendor never falls back.
This module inspects files only until load_platform() is explicitly called.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import re
import sys
import threading

EXPECTED_VERSION = '0.5.0'
EXPECTED_API = 1
# One approved module set in dependency order, used by generation and loading.
APPROVED_MODULES = (
    ('ai_platform', 'src/ai_platform/__init__.py'),
    ('ai_platform.contracts', 'src/ai_platform/contracts/__init__.py'),
    ('ai_platform.contracts.tools', 'src/ai_platform/contracts/tools.py'),
    ('ai_platform.contracts.inference', 'src/ai_platform/contracts/inference.py'),
    ('ai_platform.contracts.media', 'src/ai_platform/contracts/media.py'),
    ('ai_platform.control', 'src/ai_platform/control/__init__.py'),
    ('ai_platform.control.resources', 'src/ai_platform/control/resources.py'),
    ('ai_platform.runtimes', 'src/ai_platform/runtimes/__init__.py'),
    ('ai_platform.runtimes.llama_cpp', 'src/ai_platform/runtimes/llama_cpp.py'),
    ('ai_platform.runtimes.comfyui', 'src/ai_platform/runtimes/comfyui.py'),
    ('ai_platform.runtimes.process', 'src/ai_platform/runtimes/process.py'),
    ('ai_platform.runtimes.upscale', 'src/ai_platform/runtimes/upscale.py'),
    ('ai_platform.runtimes.whisperx', 'src/ai_platform/runtimes/whisperx.py'),
    ('ai_platform.tools', 'src/ai_platform/tools/__init__.py'),
    ('ai_platform.tools.files', 'src/ai_platform/tools/files.py'),
    ('ai_platform.tools.common', 'src/ai_platform/tools/common.py'),
    ('ai_platform.tools.services', 'src/ai_platform/tools/services.py'),
    ('ai_platform.tools.process', 'src/ai_platform/tools/process.py'),
    ('ai_platform.tools.git', 'src/ai_platform/tools/git.py'),
    ('ai_platform.tools.document_extract', 'src/ai_platform/tools/document_extract.py'),
    ('ai_platform.tools.documents', 'src/ai_platform/tools/documents.py'),
    ('ai_platform.tools.http_fetch', 'src/ai_platform/tools/http_fetch.py'),
    ('ai_platform.tools.web', 'src/ai_platform/tools/web.py'),
    ('ai_platform.tools.deepseek_web', 'src/ai_platform/tools/deepseek_web.py'),
    ('ai_platform.tools.mcp_protocol', 'src/ai_platform/tools/mcp_protocol.py'),
    ('ai_platform.tools.mcp', 'src/ai_platform/tools/mcp.py'),
    ('ai_platform.tools.registry', 'src/ai_platform/tools/registry.py'),
    ('ai_platform.providers', 'src/ai_platform/providers/__init__.py'),
    ('ai_platform.providers.common', 'src/ai_platform/providers/common.py'),
    ('ai_platform.providers.diagnostics', 'src/ai_platform/providers/diagnostics.py'),
    ('ai_platform.providers.native_transport', 'src/ai_platform/providers/native_transport.py'),
    ('ai_platform.providers.interactive', 'src/ai_platform/providers/interactive.py'),
    ('ai_platform.providers.local_gateway', 'src/ai_platform/providers/local_gateway.py'),
    ('ai_platform.providers.media_jobs', 'src/ai_platform/providers/media_jobs.py'),
    ('ai_platform.agent_runtime', 'src/ai_platform/agent_runtime/__init__.py'),
    ('ai_platform.agent_runtime.tool_batch', 'src/ai_platform/agent_runtime/tool_batch.py'),
    ('ai_platform.agent_runtime.interactive', 'src/ai_platform/agent_runtime/interactive.py'),
    ('ai_platform.agent_runtime.native_session', 'src/ai_platform/agent_runtime/native_session.py'),
    ('ai_platform.agent_runtime.prompt_compiler', 'src/ai_platform/agent_runtime/prompt_compiler.py'),
)
_LOCK = threading.RLock()
DOCUMENT_PACKAGES = ('defusedxml','defusedxml-0.7.1.dist-info','et_xmlfile','et_xmlfile-2.0.0.dist-info',
                     'openpyxl','openpyxl-3.1.5.dist-info','pypdf','pypdf-6.20.1.dist-info')


class PlatformDependencyError(ValueError):
    """A shared dependency needs explicit repair; never silently replace it."""


def platform_root(app_root=None):
    app = Path(app_root) if app_root is not None else Path(__file__).resolve().parents[2]
    vendor = app / 'vendor' / 'ai_platform'
    if vendor.exists():
        return vendor.resolve()
    # Tools/Workbench/<application> -> Tools/AIPlatform. Also relocatable as a tree.
    return (app.parent.parent / 'AIPlatform').resolve()


def _checked_sources(app_root=None):
    """Capture and verify immutable bytes; imports must execute these same bytes."""
    root = platform_root(app_root)
    manifest_path = root / 'manifest.json'
    try:
        raw_manifest = manifest_path.read_bytes()
        if len(raw_manifest) > 65536:
            raise ValueError('oversized manifest')
        manifest = json.loads(raw_manifest)
        if (not isinstance(manifest, dict) or manifest.get('schema_version') != 1
                or manifest.get('version') != EXPECTED_VERSION
                or type(manifest.get('api_version')) is not int
                or manifest['api_version'] != EXPECTED_API):
            raise ValueError('incompatible manifest')
        files = manifest.get('files')
        if not isinstance(files, dict) or not files or len(files) > 128:
            raise ValueError('invalid file list')
        required = {path for _, path in APPROVED_MODULES}
        if set(files) != required:
            raise ValueError('unexpected package file set')
        snapshot = {str(manifest_path): hashlib.sha256(raw_manifest).hexdigest()}
        sources = {}
        for relative, expected in files.items():
            if not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
                raise ValueError('invalid digest')
            path = root / relative
            if not path.resolve().is_relative_to(root):
                raise ValueError('file escapes source root')
            raw = path.read_bytes()
            actual = hashlib.sha256(raw).hexdigest()
            if actual != expected:
                raise ValueError('source hash mismatch: ' + relative)
            ast.parse(raw, filename=relative)
            snapshot[str(path)] = actual
            sources[relative] = raw
        package = root / 'src' / 'ai_platform'
        actual_files = {p.relative_to(root).as_posix() for p in package.rglob('*.py')}
        if actual_files != set(files):
            raise ValueError('unlisted Python source')
        assets = manifest.get('assets', {})
        if not isinstance(assets, dict) or len(assets)>4096:
            raise ValueError('invalid dependency assets')
        actual_assets = set()
        for package_name in DOCUMENT_PACKAGES:
            folder = root / 'vendor' / 'documents' / package_name
            required_entry = 'METADATA' if package_name.endswith('.dist-info') else '__init__.py'
            if not (folder/required_entry).is_file():
                raise ValueError('document dependency missing')
            for path in folder.rglob('*'):
                if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
                    actual_assets.add(path.relative_to(root).as_posix())
        all_assets = {p.relative_to(root).as_posix() for p in (root/'vendor'/'documents').rglob('*')
                      if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc'}
        if all_assets != actual_assets:
            raise ValueError('unapproved document dependency')
        if set(assets) != actual_assets:
            raise ValueError('document dependency file set differs')
        for relative, expected in assets.items():
            path = root / relative
            if not path.resolve().is_relative_to(root/'vendor'/'documents'):
                raise ValueError('dependency escapes source root')
            raw = path.read_bytes()
            if len(raw)>8*1024*1024 or hashlib.sha256(raw).hexdigest()!=expected:
                raise ValueError('document dependency changed')
            snapshot[str(path)] = expected
        return snapshot, sources
    except (OSError, ValueError, TypeError, SyntaxError, RecursionError) as error:
        # Do not echo manifest contents or arbitrary source text into the UI.
        raise PlatformDependencyError(
            '公共能力库缺失、损坏或版本不兼容；需要 AIPlatform '
            + EXPECTED_VERSION + ' / API ' + str(EXPECTED_API)
            + '。请检查平台安装与清单；不会自动回滚共享文件。'
        ) from error


def platform_snapshot(app_root=None):
    """Verify all approved Python sources without executing them; return hashes."""
    return _checked_sources(app_root)[0]


class _VerifiedLoader(importlib.machinery.SourceFileLoader):
    def __init__(self, name, path, source):
        super().__init__(name, str(path))
        self.source = source

    def get_code(self, fullname):
        # -B disables cache writes, not reads. Never consult pyc or reopen source.
        return compile(self.source, self.path, 'exec', dont_inherit=True)


def load_platform():
    """Load the verified package under its canonical identity, with no sys.path edits."""
    with _LOCK:
        snapshot, sources = _checked_sources()
        root = platform_root()
        signature = (str(root), tuple(sorted(snapshot.items())))
        existing = sys.modules.get('ai_platform')
        if existing is not None:
            if getattr(existing, '_verified_platform_signature', None) != signature:
                raise PlatformDependencyError('已加载的公共工具库来源或版本与当前清单不同；请在任务结束后重新启动应用。')
            return existing
        if any(name.startswith('ai_platform.') for name in sys.modules):
            raise PlatformDependencyError('发现来源不明的公共工具子模块；请重新启动应用后检查安装。')
        order = APPROVED_MODULES
        created = {}
        try:
            # Register every approved module before execution so even an import
            # between package initializers cannot fall through to a disk/pyc loader.
            for name, relative in order:
                path = root / relative
                loader = _VerifiedLoader(name, path, sources[relative])
                options = {'submodule_search_locations': [str(path.parent)]} if path.name == '__init__.py' else {}
                spec = importlib.util.spec_from_file_location(name, path, loader=loader, **options)
                item = importlib.util.module_from_spec(spec)
                created[name] = item
                sys.modules[name] = item
                parent, _, child = name.rpartition('.')
                if parent:
                    setattr(created[parent], child, item)
            for name, _ in order:
                created[name].__spec__.loader.exec_module(created[name])
            module = created['ai_platform']
            if module.__version__ != EXPECTED_VERSION or module.API_VERSION != EXPECTED_API:
                raise PlatformDependencyError('公共工具库声明的版本与清单不一致。')
            module._verified_platform_signature = signature
        except BaseException:
            for name, item in created.items():
                if sys.modules.get(name) is item:
                    sys.modules.pop(name, None)
            raise
        return module
