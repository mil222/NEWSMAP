"""Shared local environment and project paths."""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_CACHE_PATH = PROJECT_ROOT / "data" / "kakao_geocode_cache.json"


def preprocessing_key_env(model_group: str) -> str:
    return "OPENAI_PLATFORM_API_KEY" if model_group == "openai_luna" else "OPENAI_API_KEY"


def _load_local_env() -> None:
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        os.environ.setdefault(name.strip(), value.strip().strip("\"'"))
