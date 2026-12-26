from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="QSERVE_", env_file=".env", extra="ignore")

    environment: str = "development"
    database_url: str = "sqlite:///./qserve.db"
    database_pool_size: int = Field(default=20, ge=1)
    database_max_overflow: int = Field(default=20, ge=0)
    database_pool_timeout_seconds: int = Field(default=30, ge=1)
    storage_path: Path = Path("./var/storage")
    public_base_url: str = "http://127.0.0.1:8000"
    cors_origins: list[str] = [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "https://localhost",
        "capacitor://localhost",
    ]
    auto_create_tables: bool = False
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    offline_grant_hours: int = 168
    max_login_failures: int = 5
    login_lock_minutes: int = 15
    rate_limit_window_seconds: int = 60
    rate_limit_login: int = 30
    rate_limit_refresh: int = 60
    rate_limit_sync: int = 240
    rate_limit_sensitive: int = 60
    max_upload_bytes: int = 25 * 1024 * 1024
    max_json_bytes: int = Field(default=1024 * 1024, ge=1024)
    max_backup_bytes: int = 5 * 1024 * 1024 * 1024
    max_backup_expanded_bytes: int = Field(default=10 * 1024**3, ge=1024 * 1024)
    max_backup_expansion_ratio: float = Field(default=4.0, gt=0, le=20)
    maintenance_mode: bool = False
    time_drift_seconds: int = 300
    signing_private_key: SecretStr | None = None
    signing_private_key_file: Path | None = None
    signing_previous_keys: list[str] = []
    signing_previous_key_files: list[Path] = []
    mfa_encryption_key: SecretStr | None = None
    mfa_encryption_key_file: Path | None = None
    mfa_issuer: str = "QServe"
    bootstrap_admin_username: str = Field(default="admin", min_length=1, max_length=120)
    bootstrap_admin_password: SecretStr | None = None
    smtp_host: str | None = None
    smtp_port: int = 25
    smtp_from: str = "qserve@localhost"
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_use_tls: bool = False
    smtp_timeout_seconds: int = 10
    requalification_warning_days: int = 30
    calibration_warning_days: int = 30
    docs_enabled: bool = True

    def signing_key_bytes(self) -> bytes | None:
        if self.signing_private_key_file is not None:
            return self.signing_private_key_file.read_bytes().strip()
        if self.signing_private_key is not None:
            return self.signing_private_key.get_secret_value().encode()
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
