"""Versioned prompts loaded from prompts/<name>/vN.yaml into LangChain templates.

Each file holds: id, version, description, changelog, system, human.
The prompt id and version are written to the audit log on every LLM call.
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from langchain_core.prompts import ChatPromptTemplate

PROMPTS_DIR = Path(__file__).resolve().parent.parent.parent / "prompts"


@dataclass(frozen=True)
class Prompt:
    id: str
    version: str
    template: ChatPromptTemplate
    path: str


def _version_key(path: Path) -> int:
    m = re.fullmatch(r"v(\d+)", path.stem)
    return int(m.group(1)) if m else -1


@lru_cache(maxsize=32)
def load_prompt(name: str, version: str | None = None) -> Prompt:
    folder = PROMPTS_DIR / name
    if version:
        path = folder / f"{version}.yaml"
    else:
        candidates = sorted(folder.glob("v*.yaml"), key=_version_key)
        if not candidates:
            raise FileNotFoundError(f"No prompt versions in {folder}")
        path = candidates[-1]
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    template = ChatPromptTemplate.from_messages([("system", spec["system"]), ("human", spec["human"])])
    return Prompt(id=spec["id"], version=str(spec["version"]), template=template,
                  path=str(path.relative_to(PROMPTS_DIR.parent)))
