"""Portable configuration for rag_v2."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    import winreg
except ImportError:
    winreg = None


def _user_environment_value(name: str) -> str | None:
    """Read a Windows User environment variable without printing it."""
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return str(value).strip() or None


def _setting(name: str, default: str = "") -> str:
    val = os.getenv(name)
    if val is not None and val.strip():
        return val.strip()
    reg_val = _user_environment_value(name)
    if reg_val:
        return reg_val
    return default.strip()


def _float_setting(name: str, default: float) -> float:
    raw = _setting(name, "")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _int_setting(name: str, default: int) -> int:
    raw = _setting(name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class Settings:
    base_dir: Path
    repo_root: Path
    data_dir: Path
    models_dir: Path
    api_key: str
    api_base_url: str
    chat_model: str
    http_proxy: str
    device: str
    rerank_enabled: str
    daily_budget_cny: float
    monthly_budget_cny: float
    user_daily_limit: int
    host: str
    port: int
    admin_default_password: str
    user_default_password: str
    input_cny_per_million: float
    output_cny_per_million: float
    allowed_cidrs: str = ""
    trusted_proxy_cidrs: str = ""
    embed_api_url: str = ""
    embed_api_model: str = "qwen3-embedding:8b"
    rerank_api_url: str = ""

    @property
    def corpus_db_path(self) -> Path:
        return self.data_dir / "corpus.sqlite"

    @property
    def embeddings_path(self) -> Path:
        return self.data_dir / "embeddings.f16.npy"

    @property
    def export_manifest_path(self) -> Path:
        return self.data_dir / "export_manifest.json"

    @property
    def app_db_path(self) -> Path:
        return self.data_dir / "app.sqlite"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def api_ready(self) -> bool:
        return bool(self.api_key and self.api_base_url and self.chat_model)

    @classmethod
    def load(cls, *, data_dir: Path | str | None = None) -> "Settings":
        base_dir = Path(__file__).resolve().parent
        repo_root = base_dir.parent
        resolved_data = Path(data_dir) if data_dir is not None else Path(
            _setting("RAG_V2_DATA_DIR") or str(base_dir / "data")
        )
        resolved_models = Path(
            _setting("RAG_V2_MODELS_DIR") or str(repo_root / "models")
        )
        return cls(
            base_dir=base_dir,
            repo_root=repo_root,
            data_dir=resolved_data,
            models_dir=resolved_models,
            api_key=_setting("RAG_API_KEY") or _setting("DEEPSEEK_API_KEY"),
            api_base_url=_setting("RAG_API_BASE_URL", "https://api.deepseek.com").rstrip("/"),
            chat_model=_setting("RAG_CHAT_MODEL", "deepseek-chat"),
            http_proxy=_setting("RAG_V2_HTTP_PROXY", ""),
            device=_setting("RAG_V2_DEVICE", "auto").lower(),
            rerank_enabled=_setting("RAG_V2_RERANK_ENABLED", "auto").lower(),
            daily_budget_cny=_float_setting("RAG_V2_DAILY_BUDGET_CNY", 10.0),
            monthly_budget_cny=_float_setting("RAG_V2_MONTHLY_BUDGET_CNY", 100.0),
            user_daily_limit=_int_setting("RAG_V2_USER_DAILY_LIMIT", 100),
            host=_setting("RAG_V2_HOST", "127.0.0.1"),
            port=_int_setting("RAG_V2_PORT", 8899),
            admin_default_password=_setting("RAG_V2_ADMIN_PASSWORD"),
            user_default_password=_setting("RAG_V2_USER_PASSWORD"),
            input_cny_per_million=_float_setting("RAG_V2_INPUT_CNY_PER_M", 2.0),
            output_cny_per_million=_float_setting("RAG_V2_OUTPUT_CNY_PER_M", 3.0),
            allowed_cidrs=_setting("RAG_V2_ALLOWED_CIDRS", ""),
            trusted_proxy_cidrs=_setting("RAG_V2_TRUSTED_PROXY_CIDRS", ""),
            embed_api_url=_setting("RAG_V2_EMBED_API_URL", ""),
            embed_api_model=_setting("RAG_V2_EMBED_API_MODEL", "qwen3-embedding:8b"),
            rerank_api_url=_setting("RAG_V2_RERANK_API_URL", ""),
        )

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
