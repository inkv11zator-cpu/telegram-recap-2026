"""Загрузка и базовая проверка настроек из .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=BASE_DIR / ".env")


def _env_int(name: str, default: Optional[int] = None, minimum: Optional[int] = None, maximum: Optional[int] = None) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        if default is None:
            raise ValueError(f"Не задана обязательная переменная {name}")
        val = default
    else:
        try:
            val = int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"{name} должно быть целым числом (получено: {raw!r})") from exc

    if minimum is not None and val < minimum:
        val = minimum
    if maximum is not None and val > maximum:
        val = maximum
    return val


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, float(raw.strip()))
    except ValueError as exc:
        raise ValueError(f"{name} должно быть числом (получено: {raw!r})") from exc


def _env_str(name: str, default: str = "", required: bool = False) -> str:
    raw = os.getenv(name)
    val = raw.strip() if raw is not None else default
    if required and not val:
        raise ValueError(f"Не задана обязательная переменная {name}")
    return val


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env_str(name, default="")
    if not raw:
        return default
    norm = raw.strip().lower()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    return default


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    api_id: int
    api_hash: str
    year: int
    max_concurrent_jobs: int
    max_dialogs: int
    max_messages_per_dialog: int
    request_pause_sec: float
    timezone_offset_hours: int
    custom_font_path: Optional[str]
    ai_provider: str
    gemini_api_key: Optional[str]
    gemini_model: str
    openai_api_key: Optional[str]
    openai_base_url: str
    openai_model: str
    ai_snippets_limit: int
    recap_ttl_seconds: int
    webapp_enabled: bool
    webapp_host: str
    webapp_port: int
    webapp_url: Optional[str]

    @property
    def has_mtproto_credentials(self) -> bool:
        return self.api_id > 0 and bool(self.api_hash) and "your_" not in self.api_hash.lower()

    @property
    def ai_enabled(self) -> bool:
        provider = self.ai_provider.lower()
        if provider == "none":
            return False
        if provider == "gemini":
            return bool(self.gemini_api_key)
        if provider == "openai":
            return bool(self.openai_api_key)
        return bool(self.gemini_api_key or self.openai_api_key)

    @property
    def has_public_webapp(self) -> bool:
        url = (self.webapp_url or "").lower()
        return self.webapp_enabled and url.startswith("https://")


def load_settings() -> Settings:
    bot_token = _env_str("BOT_TOKEN", required=True)
    api_id = _env_int("API_ID", default=0, minimum=0)
    api_hash = _env_str("API_HASH", default="")

    return Settings(
        bot_token=bot_token,
        api_id=api_id,
        api_hash=api_hash,
        year=_env_int("YEAR", default=2026, minimum=2013, maximum=2100),
        # Держим максимум 1-2 параллельных обхода, чтобы не ловить FloodWait
        max_concurrent_jobs=_env_int("MAX_CONCURRENT_JOBS", default=2, minimum=1, maximum=2),
        max_dialogs=_env_int("MAX_DIALOGS", default=0, minimum=0, maximum=10000),
        max_messages_per_dialog=_env_int("MAX_MESSAGES_PER_DIALOG", default=0, minimum=0, maximum=1000000),
        request_pause_sec=_env_float("REQUEST_PAUSE_SEC", default=0.05, minimum=0.0),
        timezone_offset_hours=_env_int("TIMEZONE_OFFSET_HOURS", default=3, minimum=-12, maximum=14),
        custom_font_path=_env_str("CUSTOM_FONT_PATH", default="") or None,
        ai_provider=_env_str("AI_PROVIDER", default="auto").lower(),
        gemini_api_key=_env_str("GEMINI_API_KEY", default="") or None,
        gemini_model=_env_str("GEMINI_MODEL", default="gemini-4-hydrogen"),
        openai_api_key=_env_str("OPENAI_API_KEY", default="") or None,
        openai_base_url=_env_str("OPENAI_BASE_URL", default="https://api.openai.com/v1").rstrip("/"),
        openai_model=_env_str("OPENAI_MODEL", default="gpt-4o-mini"),
        ai_snippets_limit=_env_int("AI_SNIPPETS_LIMIT", default=12, minimum=0, maximum=25),
        recap_ttl_seconds=_env_int("RECAP_TTL_SECONDS", default=1800, minimum=300, maximum=7200),
        webapp_enabled=_env_bool("WEBAPP_ENABLED", default=True),
        webapp_host=_env_str("WEBAPP_HOST", default="0.0.0.0") or "0.0.0.0",
        webapp_port=_env_int("WEBAPP_PORT", default=8080, minimum=1, maximum=65535),
        webapp_url=_env_str("WEBAPP_URL", default="").rstrip("/") or None,
    )
