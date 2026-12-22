"""Compatibility exports for the pre-registry Qwen3.5 backend path."""

from interaction_paradigms.executors.qwen35 import (
    DEFAULT_SYSTEM_PROMPT,
    Qwen35GuiExecutor,
    parse_qwen35_action,
)


Qwen35GuiBackend = Qwen35GuiExecutor
SYSTEM_PROMPT = DEFAULT_SYSTEM_PROMPT
parse_gui_action = parse_qwen35_action

__all__ = ["Qwen35GuiBackend", "SYSTEM_PROMPT", "parse_gui_action"]
