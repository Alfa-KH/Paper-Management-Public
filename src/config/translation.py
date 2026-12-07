"""Translation settings and local secrets; never serialize credentials."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_local_environment(root: Path = PROJECT_ROOT) -> None:
    # Explicit path: do not search the vault or parent directories for secrets.
    load_dotenv(root / ".env", override=False, interpolate=False)


def api_key_available() -> bool:
    load_local_environment()
    return bool(os.environ.get("OPENAI_API_KEY", "").strip())


@dataclass(frozen=True)
class TranslationSettings:
    enabled: bool = False
    model: str = "gpt-6.2-sol"

    @classmethod
    def from_settings(cls, settings: dict) -> TranslationSettings:
        data = settings.get("translation", {})
        if not isinstance(data, dict):
            raise ValueError("translation must be a mapping")
        enabled = data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError("translation.enabled must be a boolean")
        model = data.get("model", "gpt-6.2-sol")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("translation.model must be a nonempty string")
        return cls(enabled=enabled, model=model)
