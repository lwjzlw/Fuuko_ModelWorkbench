"""Compatibility entry; implementation lives in AIPlatform."""
import sys
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.tools import mcp_protocol as _impl
sys.modules[__name__] = _impl
