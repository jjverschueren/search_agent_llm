from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_mode: Literal["fixture", "live"] = "fixture"
    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_model: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    input_usd_per_million: float = Field(default=10, gt=0)
    output_usd_per_million: float = Field(default=50, gt=0)
    request_budget_usd: float = Field(default=0.25, gt=0, le=10)
    max_output_tokens: int = Field(default=1200, ge=128, le=8192)
    max_turns: int = Field(default=6, ge=1, le=20)
    request_timeout_s: float = Field(default=20, gt=0, le=120)
    agent_timeout_s: float = Field(default=90, gt=0, le=300)
    max_retries: int = Field(default=2, ge=0, le=4)
    reader_token: SecretStr = SecretStr("")
    reviewer_token: SecretStr = SecretStr("")
    data_dir: Path = Path("var")
    corpus_path: Path = Path("data/corpus.jsonl")
    indicators_path: Path = Path("data/indicators.json")

    @model_validator(mode="after")
    def live_credentials(self) -> "Settings":
        if self.openrouter_base_url != "https://openrouter.ai/api/v1":
            raise ValueError("Only the official OpenRouter HTTPS endpoint is supported")
        if self.app_mode == "live":
            if not self.openrouter_api_key.get_secret_value() or not self.openrouter_model:
                raise ValueError("Live mode requires OPENROUTER_API_KEY and OPENROUTER_MODEL")
            if "latest" in self.openrouter_model or self.openrouter_model.endswith(":free"):
                raise ValueError("Choose a fixed paid model ID for reproducible live runs")
        return self
