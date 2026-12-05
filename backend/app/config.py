"""Local server configuration."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

OPENAI_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_MODEL = "gpt-6.1-terra"
DEFAULT_REVIEWER_MODEL = "gpt-6.1-terra"
SQL_MODEL = "gpt-6.1-terra"
PYTHON_MODEL = "gpt-6.1-terra"


@dataclass(frozen=True)
class Settings:
    database_url: str
    api_key: str
    model: str
    sql_model: str
    python_model: str = PYTHON_MODEL
    reviewer_model: str = ""

    @classmethod
    def load(cls):
        load_dotenv(Path(__file__).resolve().parents[2] / ".env")
        return cls(
            database_url=os.getenv("DATABASE_URL", "").strip(),
            api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            model=os.getenv("OPENAI_MODEL", "").strip() or DEFAULT_MODEL,
            sql_model=os.getenv("OPENAI_SQL_MODEL", "").strip() or SQL_MODEL,
            python_model=os.getenv("OPENAI_PYTHON_MODEL", "").strip() or PYTHON_MODEL,
            reviewer_model=os.getenv("OPENAI_REVIEWER_MODEL", "").strip() or DEFAULT_REVIEWER_MODEL,
        )
