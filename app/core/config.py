"""All settings are read here. Environment variables win over .env in the project root."""
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "configs" / "models.json"


class ModelConfig(BaseModel):
    """A model that can be used. Only administrators set these: a free choice of address would let anyone
    send notes to an unknown server or make the service call the internal network."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    label: str = Field(min_length=1)     # shown to users
    base_url: str                        # OpenAI-compatible API
    model: str = Field(min_length=1)     # model name at that API
    key_env: str = ""                    # .env variable with the shared key; if none, users enter their own
    needs_key: bool = True               # false for a local model without keys
    json_mode: bool = True               # false if the API does not support response_format
    temperature: float | None = 0        # null if the model does not accept it
    api_key: str = Field(default="", repr=False, exclude=True)  # filled in from key_env

    @field_validator("base_url")
    @classmethod
    def encrypted_unless_local(cls, value: str) -> str:
        url = urlsplit(value)
        if not url.hostname or (url.scheme != "https" and not (
                url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise ValueError("must start with https://, or http:// for a model on this computer")
        return value

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).hostname

    def with_key(self, key: str) -> Self:
        return self.model_copy(update={"api_key": key})


DEEPSEEK = ModelConfig(id="deepseek", label="DeepSeek", base_url="https://api.deepseek.com",
                       model="deepseek-flash", key_env="DEEPSEEK_API_KEY")


@dataclass(frozen=True)
class Settings:
    models: tuple[ModelConfig, ...] = (DEEPSEEK,)  # the first one is the default
    timeout_seconds: float = 400
    max_retries: int = 2
    database_path: Path = ROOT / "data" / "app.db"
    codes_path: Path = ROOT / "data" / "processed" / "icd10cm.db"  # without it, no codes are suggested
    # Per user and UTC day, for shared keys only: someone else pays for these
    daily_notes: int = 10
    daily_questions: int = 20

    def model(self, model_id: str) -> ModelConfig:
        return next(model for model in self.models if model.id == model_id)


def load_models(path: Path) -> list[ModelConfig]:
    entries = json.loads(path.read_text(encoding="utf-8"))
    if any("api_key" in entry for entry in entries):
        raise ValueError(f"Keys do not belong in {path.name}. "
                         "Put them in .env and name the variable in key_env.")
    return [ModelConfig(**entry) for entry in entries]


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    deepseek = DEEPSEEK.model_copy(update={"model": os.getenv("DEEPSEEK_MODEL") or DEEPSEEK.model})
    models = [deepseek, *load_models(MODELS)]
    if len({model.id for model in models}) < len(models):
        raise ValueError(f"Two models in {MODELS.name} have the same id (deepseek is built in)")
    return Settings(
        models=tuple(m.with_key(os.getenv(m.key_env, "") if m.key_env else "") for m in models),
        # Relative paths are resolved against the project root
        database_path=ROOT / (os.getenv("DATABASE_PATH") or Settings.database_path),
        codes_path=ROOT / (os.getenv("CODES_PATH") or Settings.codes_path),
        daily_notes=int(os.getenv("DAILY_NOTES") or Settings.daily_notes),
        daily_questions=int(os.getenv("DAILY_QUESTIONS") or Settings.daily_questions),
    )
