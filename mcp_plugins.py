"""Compatibility entry; implementation lives in AIPlatform."""
import sys
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.tools import mcp as _impl
import local_settings
_impl.configure_node_dir(local_settings.node_dir())
sys.modules[__name__] = _impl
