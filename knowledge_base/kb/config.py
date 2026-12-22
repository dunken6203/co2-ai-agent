"""設定：全部來自環境變數或 .env，換部署位置時不用改程式。"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    data_dir: Path
    edition: str = "personal"
    host: str = "127.0.0.1"
    port: int = 8100
    allowed_hosts: list[str] = field(default_factory=lambda: ["localhost", "127.0.0.1"])
    cookie_secure: bool = False
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    local_llm_url: str = ""
    local_llm_model: str = ""
    max_upload_mb: int = 50

    def __post_init__(self):
        if self.edition not in ("personal", "company"):
            raise ValueError("KB_EDITION 只能是 personal 或 company")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kb.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def engines(self) -> list[str]:
        """可用的回答方式；search（只搜尋、不用 AI）永遠可用。"""
        out = []
        if self.local_llm_url and self.local_llm_model:
            out.append("local")
        if self.gemini_api_key:
            out.append("cloud")
        return out + ["search"]


def load_settings() -> Settings:
    load_dotenv(BASE_DIR / ".env")
    env = lambda key, default="": (os.getenv(key) or default).strip()
    return Settings(
        data_dir=Path(env("KB_DATA_DIR") or BASE_DIR / "data"),
        edition=env("KB_EDITION", "personal"),
        host=env("KB_HOST", "127.0.0.1"),
        port=int(env("KB_PORT", "8100")),
        allowed_hosts=[h.strip() for h in env("KB_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()],
        cookie_secure=env("KB_COOKIE_SECURE", "0") == "1",
        gemini_api_key=env("GEMINI_API_KEY"),
        gemini_model=env("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        local_llm_url=env("LOCAL_LLM_URL"),
        local_llm_model=env("LOCAL_LLM_MODEL"),
    )
