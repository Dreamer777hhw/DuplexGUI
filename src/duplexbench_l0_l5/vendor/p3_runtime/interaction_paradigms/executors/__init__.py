"""Model-specific GUI executor adapters and selection registry."""

from .qwen35 import Qwen35GuiExecutor
from .registry import (
    available_gui_executors,
    create_gui_executor,
    register_gui_executor,
)


register_gui_executor(
    "qwen35",
    Qwen35GuiExecutor,
    aliases=("qwen3.5", "qwen3.5-9b", "qwen35_gui"),
)

__all__ = [
    "Qwen35GuiExecutor",
    "available_gui_executors",
    "create_gui_executor",
    "register_gui_executor",
]
