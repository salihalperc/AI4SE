"""Versioned prompt templates.

Each template is a file `<name>_v<N>.md` in this directory with two sections:

    ### SYSTEM
    ...
    ### USER
    ...

Placeholders use `string.Template` syntax (`$code`, `${mutant_diff}`), so the braces in Python code
never clash with the template syntax. Rendering fails on a missing placeholder. The file's SHA-256 is
logged with every call, so each logged prompt can be traced to the exact template version.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from string import Template

PROMPT_DIR = Path(__file__).resolve().parent
# Current templates. D23: the four task templates show the same example structure, including the
# `from solution import <entry_point>` line. v4: D26a (kill template: the mutant survives every current test,
# use a new input) and D28 (float tolerance line in all four). Older versions are in git history.
SUITE_PROMPT = "m1_suite_v4"
MORE_PROMPT = "m1_more_v4"
KILL_PROMPT = "m2_kill_mutant_v4"
REPAIR_PROMPT = "repair_v4"
FORMAT_REPAIR_PROMPT = "format_repair_v1"
TASK_PROMPTS = (SUITE_PROMPT, MORE_PROMPT, KILL_PROMPT, REPAIR_PROMPT)

_SYSTEM = "### SYSTEM"
_USER = "### USER"


@dataclass(frozen=True)
class PromptTemplate:
    name: str          # e.g. "m1_suite_v4"
    system: str
    user: str
    sha256: str

    def render(self, **values: str) -> list[dict[str, str]]:
        """Return chat messages. Raises KeyError if a placeholder has no value.

        Templates with an empty SYSTEM section (repair prompts, which are follow-up turns) render to a
        single user message.
        """
        messages = []
        if self.system:
            messages.append({"role": "system", "content": Template(self.system).substitute(values)})
        messages.append({"role": "user", "content": Template(self.user).substitute(values)})
        return messages


def load_prompt(name: str, directory: Path = PROMPT_DIR) -> PromptTemplate:
    path = directory / f"{name}.md"
    text = path.read_text(encoding="utf-8")
    if text.count(_SYSTEM) != 1 or text.count(_USER) != 1 or text.index(_SYSTEM) > text.index(_USER):
        raise ValueError(f"{path.name}: needs exactly one '{_SYSTEM}' section followed by one '{_USER}' section")
    sys_part, user_part = text.split(_USER)
    system = sys_part.split(_SYSTEM, 1)[1].strip()
    return PromptTemplate(name=name, system=system, user=user_part.strip(),
                          sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
