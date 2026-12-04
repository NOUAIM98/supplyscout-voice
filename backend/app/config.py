from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parents[1]


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return frozenset(item.strip() for item in value.split(",") if item.strip())
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    cors_allowed_origins: str = "http://localhost:3000"
    rag_mode: Literal["disabled", "fake", "postgres"] = "disabled"
    rag_embedding_provider: Literal["fastembed"] = "fastembed"
    rag_embedding_model: str = "BAAI/bge-small-en-v1.5"
    rag_embedding_cache_dir: str | None = None
    database_url: str | None = None
    # Disposable LOCAL Postgres for the Postgres-only tests (migration round-trip,
    # concurrency). Read from backend/.env like every other setting; never used by the app.
    test_database_url: str | None = None
    portfolio_demo_only: bool = True
    demo_create_rate_limit: int = Field(default=10, gt=0)
    demo_create_rate_window_seconds: int = Field(default=3600, gt=0)
    # "vapi" places real calls, but only once every live guard passes (see guard.py).
    call_provider_mode: Literal["fake", "vapi"] = "fake"
    live_calls_enabled: bool = False
    # Comma-separated in the environment; parsed into exact-match sets (never substring).
    allowed_call_recipients: Annotated[frozenset[str], NoDecode] = frozenset()
    allowed_call_countries: Annotated[frozenset[str], NoDecode] = frozenset()
    # Vapi (Phase 2). Empty by default; the factory refuses vapi mode without them.
    vapi_api_key: SecretStr | None = None
    vapi_assistant_id: str | None = None
    vapi_phone_number_id: str | None = None
    # Id of the structured output built from docs/vapi/structured_output_schema.json;
    # results are read from artifact.structuredOutputs[<this id>].result only.
    vapi_structured_output_id: str | None = None
    # HMAC custom credential: x-signature = hex(HMAC-SHA256(secret, f"{x-timestamp}.{raw body}")).
    vapi_webhook_hmac_secret: SecretStr | None = None
    # Must exceed Vapi's total retry delay: retries reuse the original timestamp.
    vapi_webhook_max_skew_seconds: int = Field(default=900, gt=0)
    vapi_base_url: str = "https://api.vapi.ai"
    vapi_request_timeout_seconds: float = Field(default=10.0, gt=0, le=60)

    @field_validator("allowed_call_recipients", mode="before")
    @classmethod
    def _parse_recipients(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("allowed_call_countries", mode="before")
    @classmethod
    def _parse_countries(cls, value: object) -> object:
        value = _split_csv(value)
        if isinstance(value, (set, frozenset)):
            return frozenset(str(item).upper() for item in value)
        return value

    @property
    def allowed_cors_origins(self) -> tuple[str, ...]:
        origins = tuple(
            origin.strip()
            for origin in self.cors_allowed_origins.split(",")
            if origin.strip()
        )
        if "*" in origins:
            raise ValueError("CORS wildcard origins are not allowed")
        return origins or ("http://localhost:3000",)


settings = Settings()
