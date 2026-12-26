from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(override=False)
except ImportError:
    pass


@dataclass(frozen=True)
class Settings:
    database_path: Path
    data_dir: Path
    eval_hook_enabled: bool
    public_path_prefix: str
    max_upload_mb: int
    ocr_engine: str
    soap_base_url: str | None
    soap_username: str | None
    soap_password: str | None
    clause_llm_base_url: str | None
    clause_llm_api_key: str | None
    clause_llm_model: str | None
    auth_enabled: bool = False
    session_signing_key: str | None = None
    auth_users_json: str | None = None
    secure_cookies: bool = True
    clause_llm_provider: str = "none"
    sarvam_api_key: str | None = None


def load_settings() -> Settings:
    return Settings(
        database_path=Path(os.getenv("DATABASE_PATH", "./data/starr_claims.sqlite3")),
        data_dir=Path(os.getenv("DATA_DIR", "./data/claims")),
        eval_hook_enabled=os.getenv("EVAL_HOOK_ENABLED", "false").lower() in {"1", "true", "yes"},
        public_path_prefix=os.getenv("PUBLIC_PATH_PREFIX", "").strip().rstrip("/"),
        max_upload_mb=max(1, int(os.getenv("MAX_UPLOAD_MB", "20"))),
        ocr_engine=os.getenv("OCR_ENGINE", "auto").strip().lower(),
        soap_base_url=os.getenv("SOAP_BASE_URL") or None,
        soap_username=os.getenv("SOAP_USERNAME") or None,
        soap_password=os.getenv("SOAP_PASSWORD") or None,
        clause_llm_base_url=os.getenv("CLAUSE_LLM_BASE_URL") or None,
        clause_llm_api_key=os.getenv("CLAUSE_LLM_API_KEY") or None,
        clause_llm_model=os.getenv("CLAUSE_LLM_MODEL") or None,
        clause_llm_provider=os.getenv("CLAUSE_LLM_PROVIDER", "none").strip().lower(),
        sarvam_api_key=os.getenv("SARVAM_API_KEY") or None,
        auth_enabled=os.getenv("AUTH_ENABLED", "false").lower() in {"1", "true", "yes"},
        session_signing_key=os.getenv("SESSION_SIGNING_KEY") or None,
        auth_users_json=os.getenv("AUTH_USERS_JSON") or None,
        secure_cookies=os.getenv("SECURE_COOKIES", "true").lower() in {"1", "true", "yes"},
    )


