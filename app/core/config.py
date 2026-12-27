"""集中读取配置。环境变量优先，其次是项目根目录的 .env。"""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    api_key: str = field(default="", repr=False)  # 不出现在日志和报错里
    model: str = "deepseek-v4-flash"
    base_url: str = "https://api.deepseek.com"
    timeout_seconds: float = 400
    max_retries: int = 2
    database_path: Path = ROOT / "data" / "app.db"


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    return Settings(
        api_key=os.getenv("DEEPSEEK_API_KEY", ""),
        model=os.getenv("DEEPSEEK_MODEL") or Settings.model,
        # 相对路径以项目根目录为准
        database_path=ROOT / (os.getenv("DATABASE_PATH") or Settings.database_path),
    )
