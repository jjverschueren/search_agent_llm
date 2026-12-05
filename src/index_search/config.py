import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Public-demo defaults in one place. Each is overridable with an env var of the
# same name in upper case (RUN_BUDGET_USD, DEMO_DAILY_USD, ...).
@dataclass(frozen=True)
class PublicDefaults:
    # Each model call first reserves its worst case (max_output_tokens at the output price
    # plus the prompt), about $0.05-0.08, and up to 4 scouts run in parallel; actual runs
    # cost $0.02-0.11. The daily and monthly caps below are what bound real spend.
    run_budget_usd: float = 0.50
    plan_budget_usd: float = 0.15
    max_variables: int = 10
    demo_daily_usd: float = 1.00
    demo_monthly_usd: float = 8.00
    demo_ip_daily_requests: int = 15
    demo_code_runs_per_day: int = 3
    demo_code_max_runs: int = 10
    demo_code_plans_per_day: int = 10


PUBLIC = PublicDefaults()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Model provider. Gemini uses Google's OpenAI-compatible endpoint.
    model_provider: Literal["gemini", "openrouter"] = "gemini"
    gemini_api_key: SecretStr = SecretStr("")
    # The "smart" model plans the request and writes the report; the "fast" model
    # runs the many scout and QA calls. Empty fast model means: reuse the smart one.
    gemini_model: str = "gemini-4-hydrogen"
    gemini_fast_model: str = ""
    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_model: str = ""
    openrouter_fast_model: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Optional data-source keys. Sources without a key are disabled, not faked.
    fred_api_key: SecretStr = SecretStr("")

    # Conservative per-million-token rates used to reserve and estimate cost.
    input_usd_per_million: float = Field(default=2.0, gt=0)
    output_usd_per_million: float = Field(default=10.0, gt=0)
    run_budget_usd: float = Field(default=1.0, gt=0, le=20)
    plan_budget_usd: float = Field(default=0.10, gt=0, le=5)
    max_output_tokens: int = Field(default=4096, ge=256, le=16384)
    scout_max_turns: int = Field(default=5, ge=1, le=12)
    max_variables: int = Field(default=16, ge=1, le=40)
    request_timeout_s: float = Field(default=60, gt=0, le=180)
    run_timeout_s: float = Field(default=900, gt=0, le=3600)
    max_retries: int = Field(default=2, ge=0, le=4)
    parallel_scouts: int = Field(default=4, ge=1, le=8)

    data_dir: Path = Path("var")
    examples_dir: Path = Path("examples")

    # Public demo mode (off by default: the local tool stays loopback-only).
    # The app then sits behind a proxy (Cloudflare Worker) that adds a shared
    # secret header; visitors need an access code. See deploy/cloudrun/.
    public_mode: bool = False
    public_host: str = ""  # e.g. demo.example.com (the address visitors use)
    proxy_secret: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    turnstile_site_key: str = ""
    turnstile_secret: SecretStr = SecretStr("")
    # JSON object {code: {label, expires, runs_per_day, max_runs, plans_per_day}}.
    # A file <data_dir>/access_codes.json with the same shape overrides it.
    access_codes: str = ""
    usage_read_token: SecretStr = SecretStr("")
    public_example_url: str = ""
    # Limits, persisted in <data_dir>/public_limits.json.
    demo_daily_usd: float = Field(default=PUBLIC.demo_daily_usd, gt=0, le=50)
    demo_monthly_usd: float = Field(default=PUBLIC.demo_monthly_usd, gt=0, le=500)
    demo_ip_daily_requests: int = Field(default=PUBLIC.demo_ip_daily_requests, ge=1)
    demo_ip_daily_access_failures: int = Field(default=10, ge=1)
    demo_code_runs_per_day: int = Field(default=PUBLIC.demo_code_runs_per_day, ge=0)
    demo_code_max_runs: int = Field(default=PUBLIC.demo_code_max_runs, ge=0)
    demo_code_plans_per_day: int = Field(default=PUBLIC.demo_code_plans_per_day, ge=0)
    demo_session_days: int = Field(default=7, ge=1, le=90)

    @field_validator(
        "gemini_api_key",
        "openrouter_api_key",
        "fred_api_key",
        "proxy_secret",
        "session_secret",
        "turnstile_secret",
        "usage_read_token",
        mode="before",
    )
    @classmethod
    def strip_secret(cls, value: object) -> object:
        # Secrets pasted or piped from a shell often carry a trailing newline.
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def official_endpoint(self) -> "Settings":
        if self.openrouter_base_url != "https://openrouter.ai/api/v1":
            raise ValueError("Only the official OpenRouter HTTPS endpoint is supported")
        return self

    @model_validator(mode="after")
    def public_demo(self) -> "Settings":
        if not self.public_mode:
            return self
        # Fail closed: a public instance never starts half-configured.
        missing = [
            name
            for name, value in (
                ("PUBLIC_HOST", self.public_host),
                ("PROXY_SECRET", self.proxy_secret.get_secret_value()),
                ("SESSION_SECRET", self.session_secret.get_secret_value()),
                ("TURNSTILE_SITE_KEY", self.turnstile_site_key),
                ("TURNSTILE_SECRET", self.turnstile_secret.get_secret_value()),
            )
            if not value
        ]
        if missing:
            raise ValueError(f"PUBLIC_MODE needs {', '.join(missing)}")
        for name, secret in (
            ("PROXY_SECRET", self.proxy_secret),
            ("SESSION_SECRET", self.session_secret),
        ):
            if len(secret.get_secret_value()) < 32:
                raise ValueError(f"{name} must be at least 32 characters")
        if not re.fullmatch(r"[a-z0-9.-]+", self.public_host):
            raise ValueError("PUBLIC_HOST is a bare lowercase host name, e.g. demo.example.com")
        if self.public_example_url and not self.public_example_url.startswith("https://"):
            raise ValueError("PUBLIC_EXAMPLE_URL must be an https:// link")
        # Lower per-request budgets unless the deployment sets them explicitly.
        if "run_budget_usd" not in self.model_fields_set:
            self.run_budget_usd = PUBLIC.run_budget_usd
        if "plan_budget_usd" not in self.model_fields_set:
            self.plan_budget_usd = PUBLIC.plan_budget_usd
        if "max_variables" not in self.model_fields_set:
            self.max_variables = PUBLIC.max_variables
        return self

    @property
    def llm_configured(self) -> bool:
        if self.model_provider == "gemini":
            return bool(self.gemini_api_key.get_secret_value() and self.gemini_model)
        return bool(self.openrouter_api_key.get_secret_value() and self.openrouter_model)

    @property
    def smart_model(self) -> str:
        return self.gemini_model if self.model_provider == "gemini" else self.openrouter_model

    @property
    def fast_model(self) -> str:
        fast = (
            self.gemini_fast_model
            if self.model_provider == "gemini"
            else self.openrouter_fast_model
        )
        return fast or self.smart_model

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"
