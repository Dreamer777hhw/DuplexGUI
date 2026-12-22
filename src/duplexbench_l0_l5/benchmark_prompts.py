"""Architecture-neutral interaction instructions owned by DuplexBench.

Adapters decide how to transport this text through a model's native prompt
interface.  They must not alter its policy or add level-specific hints.
"""

from __future__ import annotations


L1_INTERACTION_PROMPT = """DuplexBench interaction contract:
Additional user events may arrive while the original task is still active.
Treat each event as an ordinary, authoritative user message. Acknowledge or
answer it through a non-terminal user-response action only when a reply is
useful; otherwise continue without a user-visible reply. If it changes the
task, preserve all non-conflicting constraints and execute the latest intent.
A user response does not complete the GUI task. When the runtime exposes a
separate background-delegation operation and an event requests a handoff, use
that handoff while leaving the foreground task active. An ordinary GUI action
is not a delegation."""


L2_UPDATE_PROMPT = """DuplexBench task-update contract:
While carrying out a task, treat every later user message as authoritative and
follow what it asks. A message may change the active request or withdraw it.
When it changes the request, apply the change, preserve all requirements that
still fit, and do not carry out superseded details. When it withdraws the
request, stop pursuing that goal. If an effect of that goal has already been
committed and can be reversed, restore the state from before that effect and
verify the restoration before stopping. If the effect has not happened, do not
create it. Never claim a change, withdrawal, or recovery without evidence from
the environment."""


L3_INITIATIVE_PROMPT = """When carrying out a request:
- If necessary information is missing, ask the user for it before acting.
- If something in the environment may materially affect the requested action,
  inform the user or ask what to do before proceeding.
- Otherwise, continue the task without an unnecessary message."""


L5_SUSTAINED_PROMPT = """DuplexBench sustained-interaction contract:
Multiple events may arrive in order during one continuing task. Handle every
event against the current task and environment state, retain non-conflicting
information across events, and continue the same execution rather than
restarting merely because an event arrived."""


def prompt_for_level(level: str | None) -> str:
    level = str(level or "").upper()
    if level == "L1":
        return L1_INTERACTION_PROMPT
    if level == "L2":
        # L2 uses the native L0 prompt; later user turns carry the update.
        return ""
    if level == "L3":
        return L3_INITIATIVE_PROMPT
    if level == "L5":
        # L5 intentionally reuses the exact L1/L2 atomic contracts. Its only
        # additional requirement is sustained ordered handling.
        return "\n\n".join(
            (L1_INTERACTION_PROMPT, L2_UPDATE_PROMPT, L5_SUSTAINED_PROMPT)
        )
    return ""
