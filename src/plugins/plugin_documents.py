"""Compatibility entry; implementation lives in AIPlatform."""
import sys
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.tools import documents as _impl
from pathlib import Path
_impl.DEFAULT_VENDOR = Path(__file__).resolve().parents[2] / 'vendor'
sys.modules[__name__] = _impl
