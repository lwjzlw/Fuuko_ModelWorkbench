"""Compatibility entry; implementation lives in AIPlatform."""
import sys
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.tools import deepseek_web as _implementation
sys.modules[__name__] = _implementation
