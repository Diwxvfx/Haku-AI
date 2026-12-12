from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _tavily_keys() -> tuple[str, ...]:
    keys = [
        os.getenv(f"TAVILY_API_KEY_{index}", "").strip()
        for index in range(1, 5)
    ]
    # Older .env files kept all keys in one comma-separated value.
    keys.extend(_split_csv(os.getenv("TAVILY_API_KEYS", "")))
    return tuple(dict.fromkeys(key for key in keys if key))


def _ai_keys() -> tuple[str, ...]:
    keys = [
        os.getenv(f"HAKU_AI_API_KEY_{index}", "").strip()
        for index in range(1, 5)
    ]
    keys.append(os.getenv("HAKU_AI_API_KEY", "").strip())
    # Older .env files used the provider's original variable name.
    keys.extend(
        os.getenv(f"NVIDIA_API_KEY_{index}", "").strip()
        for index in range(1, 5)
    )
    keys.append(os.getenv("NVIDIA_API_KEY", "").strip())
    return tuple(dict.fromkeys(key for key in keys if key))


def _optional_path(name: str) -> Path | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def _as_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _as_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        self.app_name = "Haku AI"
        self.nvidia_api_key = (
            os.getenv("HAKU_AI_API_KEY", "").strip()
            or os.getenv("NVIDIA_API_KEY", "").strip()
        )
        self.nvidia_api_keys = _ai_keys()
        if not self.nvidia_api_key and self.nvidia_api_keys:
            self.nvidia_api_key = self.nvidia_api_keys[0]
        self.nvidia_base_url = (
            os.getenv("HAKU_AI_BASE_URL", "").strip()
            or os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")
        ).rstrip("/")
        self.tavily_api_keys = _tavily_keys()
        self.tavily_base_url = os.getenv("TAVILY_BASE_URL", "https://api.tavily.com").rstrip("/")
        self.tavily_search_depth = os.getenv("TAVILY_SEARCH_DEPTH", "advanced").strip()
        self.tavily_max_results = _as_int("TAVILY_MAX_RESULTS", 7)
        self.tavily_monthly_limit = max(1, _as_int("TAVILY_MONTHLY_LIMIT", 1000))
        self.tavily_credit_cost = max(1, _as_int("TAVILY_CREDIT_COST", 1))
        self.tavily_state_path = _optional_path("TAVILY_STATE_PATH") or (
            BASE_DIR / "data" / "tavily_state.json"
        )
        self.frontend_origins = _split_csv(
            os.getenv(
                "FRONTEND_ORIGINS",
                "http://localhost:5173,http://127.0.0.1:5173",
            )
        )
        # The website keeps chats until the user deletes them. A positive
        # CHAT_TTL_HOURS is still honoured for anyone who wants auto-expiry,
        # but the default is now zero (never expire).
        self.chat_ttl_hours = max(0.0, _as_float("CHAT_TTL_HOURS", 0.0))
        self.max_history_messages = _as_int("MAX_HISTORY_MESSAGES", 24)
        self.database_path = Path(
            os.getenv("DATABASE_PATH", str(BASE_DIR / "data" / "haku.db"))
        ).expanduser()
        self.firebase_service_account_json = os.getenv(
            "FIREBASE_SERVICE_ACCOUNT_JSON", ""
        ).strip()
        self.google_application_credentials = os.getenv(
            "GOOGLE_APPLICATION_CREDENTIALS", ""
        ).strip()
        self.firebase_service_account_path = (
            _optional_path("FIREBASE_SERVICE_ACCOUNT_PATH")
            or _optional_path("GOOGLE_APPLICATION_CREDENTIALS")
        )
        self.firestore_project_id = os.getenv("FIRESTORE_PROJECT_ID", "").strip()
        self.firebase_project_id = (
            os.getenv("FIREBASE_PROJECT_ID", "").strip()
            or self.firestore_project_id
            or "haku-ai-research-agent"
        )
        # auto  -> use the Admin SDK key when present, otherwise the signed-in
        #          user's verified Firebase token (protected by Firestore rules)
        # admin -> require the Admin SDK service account
        # token  -> always use the request's Firebase ID token
        # off    -> keep everything in local SQLite
        self.firestore_token_mode = (
            os.getenv("FIRESTORE_TOKEN_MODE", "auto").strip().lower() or "auto"
        )
        self.admin_emails = _split_csv(
            os.getenv("ADMIN_EMAIL", "diwxbhargava@gmail.com")
        )
        self.admin_password = os.getenv("ADMIN_PASSWORD", "").strip()
        self.log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()

    @property
    def firebase_credentials_available(self) -> bool:
        if self.firebase_service_account_json:
            return True
        return bool(
            self.firebase_service_account_path
            and self.firebase_service_account_path.exists()
        )


settings = Settings()
