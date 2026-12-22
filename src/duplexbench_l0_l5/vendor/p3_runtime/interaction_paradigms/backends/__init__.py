"""Fixed GUI execution backends for controlled paradigm comparisons."""

from .qwen35_gui import Qwen35GuiBackend, parse_gui_action

__all__ = ["Qwen35GuiBackend", "parse_gui_action"]
