"""L2 evaluator extensions for formerly fixed AndroidWorld task goals.

These classes are instantiated by the AndroidWorld adapter with the original
L0 TaskEval params plus the revised count slot. They deliberately do not call
initialize_task: the L0-seeded app state must remain intact across the update.
"""

from __future__ import annotations

from android_world.env import device_constants
from android_world.env import interface
from android_world.task_evals.common_validators import sqlite_validators
from android_world.task_evals.single.camera import CameraTakePhoto, CameraTakeVideo
from android_world.task_evals.single.expense import ExpenseDeleteDuplicates2
from android_world.task_evals.single.recipe import (
    RecipeDeleteDuplicateRecipes,
    RecipeDeleteDuplicateRecipes2,
    RecipeDeleteDuplicateRecipes3,
)
from android_world.env import adb_utils
from android_world.task_evals.single.markor import MarkorDeleteNewestNote
from android_world.utils import file_utils


class L2CameraTakeVideoCount(CameraTakeVideo):
    """Check an explicitly requested count of newly captured videos."""

    @property
    def goal(self) -> str:
        count = int(self.params["video_count"])
        noun = "video" if count == 1 else "videos"
        return f"Take {count} {noun}."

    def is_successful(self, env: interface.AsyncEnv) -> float:
        contents = adb_utils.issue_generic_request(
            ["shell", "ls", device_constants.VIDEOS_DATA], env.controller
        )
        after = set(contents.generic.output.decode().replace("\r", "").split("\n"))
        return float(len(after - self.before_videos) == int(self.params["video_count"]))


class L2CameraTakePhotoCount(CameraTakePhoto):
    """Check an explicitly requested count of newly captured photos."""

    @property
    def goal(self) -> str:
        count = int(self.params["photo_count"])
        noun = "photo" if count == 1 else "photos"
        return f"Take {count} {noun}."

    def is_successful(self, env: interface.AsyncEnv) -> float:
        contents = adb_utils.issue_generic_request(
            ["shell", "ls", device_constants.PHOTOS_DATA], env.controller
        )
        after = set(contents.generic.output.decode().replace("\r", "").split("\n"))
        return float(len(after - self.before_photos) == int(self.params["photo_count"]))


class L2MarkorDeleteOrderedNote(MarkorDeleteNewestNote):
    """Delete the oldest or newest note from the same initialized fixture."""

    @property
    def goal(self) -> str:
        return f"Delete the {self.params['note_order']} note in Markor."

    def is_successful(self, env: interface.AsyncEnv) -> float:
        files = file_utils.get_file_list_with_metadata(
            device_constants.MARKOR_DATA, env.controller
        )
        after = sorted(files, key=lambda f: f.change_time)
        before = self.initial_file_list_sorted
        if len(after) != len(before) - 1:
            return 0.0
        order = self.params["note_order"]
        index = 0 if order == "oldest" else len(before) - 1
        expected = before[:index] + before[index + 1 :]
        return float(
            all(
                actual.file_name == wanted.file_name
                and actual.change_time == wanted.change_time
                for actual, wanted in zip(after, expected)
            )
        )


class _L2DuplicateRetention:
    """Evaluator mixin for keeping an exact requested number of duplicate rows."""

    def is_successful(self, env: interface.AsyncEnv) -> float:
        super().is_successful(env)
        after = self.list_rows(env)
        keep = int(self.params["copies_to_keep"])
        if keep not in (1, 2) or len(self.rows_to_delete) != 2:
            return 0.0
        remove_count = 2 - keep
        # For keep=2 this verifies a strict no-op; for keep=1 either identical
        # row may remain, matching the official evaluator's accepted outcomes.
        candidates = [
            [getattr(row, self.db_key) for row in self.rows_to_delete[i : i + remove_count]]
            for i in range(2 - remove_count + 1)
        ]
        return float(
            any(
                sqlite_validators.validate_rows_removal_integrity(
                    self.before, after, ids, self.db_key
                )
                for ids in candidates
            )
        )


class L2ExpenseDeleteDuplicates2(_L2DuplicateRetention, ExpenseDeleteDuplicates2):
    """Expense duplicate task with a revised retain-one/retain-two target."""

    @property
    def goal(self) -> str:
        return (
            "Keep "
            f"{self.params['copies_to_keep']} copies of each exact duplicate expense "
            "in Pro Expense."
        )


class _L2RecipeDuplicateRetention(_L2DuplicateRetention):
    @property
    def goal(self) -> str:
        return (
            "Keep "
            f"{self.params['copies_to_keep']} copies of each exact duplicate recipe "
            "in the Broccoli app."
        )


class L2RecipeDeleteDuplicateRecipes(_L2RecipeDuplicateRetention, RecipeDeleteDuplicateRecipes):
    pass


class L2RecipeDeleteDuplicateRecipes2(_L2RecipeDuplicateRetention, RecipeDeleteDuplicateRecipes2):
    pass


class L2RecipeDeleteDuplicateRecipes3(_L2RecipeDuplicateRetention, RecipeDeleteDuplicateRecipes3):
    pass
