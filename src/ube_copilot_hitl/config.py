"""Configuración de la aplicación y carga de secretos desde .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _find_env_file() -> Path | str:
    """Resuelve la ruta de .env en la raíz del proyecto o en el directorio actual."""
    candidate = Path(__file__).resolve().parents[2] / ".env"
    if candidate.is_file():
        return candidate
    return ".env"


class Settings(BaseSettings):
    """Variables de entorno y secretos tipados para el servicio."""

    model_config = SettingsConfigDict(
        env_file=_find_env_file(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Aplicación
    app_name: str = "ube-copilot-hitl"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    app_secret_key: SecretStr = Field(default=SecretStr("change-me-to-a-strong-random-secret"))

    # PostgreSQL + pgvector
    postgres_db: str = "ube_copilot"
    postgres_user: str = "ube_user"
    postgres_password: SecretStr = Field(default=SecretStr("change-me-postgres-password"))
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)

    # Redis
    redis_host: str = "localhost"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_db: int = Field(default=0, ge=0)
    redis_password: SecretStr = Field(default=SecretStr("change-me-redis-password"))

    # Observabilidad
    prometheus_port: int = Field(default=9090, ge=1, le=65535)
    grafana_port: int = Field(default=3000, ge=1, le=65535)
    grafana_admin_user: str = "admin"
    grafana_admin_password: SecretStr = Field(default=SecretStr("change-me-grafana-password"))

    # WhatsApp Business / Webhook HITL
    send_mode: Literal["OFF", "SHADOW", "LIVE"] = "OFF"
    allowed_test_numbers: str = ""
    debounce_ttl_seconds: float = Field(default=20.0, ge=0.0)
    dedup_ttl_seconds: int = Field(default=86400, ge=1)
    lock_ttl_seconds: int = Field(default=30, ge=1)
    whatsapp_default_country_code: str = "593"
    whatsapp_verify_token: SecretStr = Field(default=SecretStr("change-me-whatsapp-verify-token"))

    # PENDIENTE antes de LIVE o de exponer el servicio: login con usuario y contraseña.
    # false = /api/* abierto (solo pruebas locales); true = cerrado con 503 hasta implementarlo
    # en `api.get_current_user`.
    hitl_auth_enabled: bool = False

    # LLM Router / Writer & Catálogo RAG
    llm_router_model: str = "gpt-4o-mini"
    llm_writer_model: str = "gpt-4o-mini"
    llm_temperature: float = Field(default=0.1, ge=0.0, le=0.2)
    llm_min_confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    llm_api_key: SecretStr = Field(default=SecretStr(""))
    llm_base_url: str = "https://api.openai.com/v1"
    llm_timeout_seconds: float = Field(default=15.0, gt=0.0)
    catalog_data_dir: str = "data/processed"
    catalog_version_tag: str = "ube-2026-11-v2"

    # CORS / Consola HITL
    cors_allow_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://localhost:4173"
    )

    @property
    def cors_allow_origins_list(self) -> list[str]:
        """Lista limpia de orígenes permitidos para CORS."""
        return [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]

    @property
    def allowed_test_numbers_normalized(self) -> frozenset[str]:
        """Conjunto normalizado (formato internacional sin +) de números permitidos."""
        from ube_copilot_hitl.whatsapp.phone import parse_allowlist

        return parse_allowlist(
            self.allowed_test_numbers,
            default_country_code=self.whatsapp_default_country_code,
        )

    @property
    def database_url(self) -> str:
        """URL de conexión a PostgreSQL construida a partir de los parámetros individuales."""
        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password.get_secret_value())
        return (
            f"postgresql://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        """URL de conexión a Redis construida a partir de los parámetros individuales."""
        password = self.redis_password.get_secret_value()
        auth = f":{quote_plus(password)}@" if password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Devuelve una instancia cacheada de Settings."""
    return Settings()
