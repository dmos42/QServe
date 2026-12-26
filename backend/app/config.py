import base64
import binascii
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
    backup_encryption_key: SecretStr | None = None
    backup_encryption_key_file: Path | None = None
    backup_encryption_previous_keys: list[SecretStr] = []
    backup_encryption_previous_key_files: list[Path] = []
    allow_legacy_plaintext_restore: bool = False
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

    @staticmethod
    def _backup_key_bytes(value: bytes) -> bytes:
        try:
            decoded = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            decoded = b""
        if len(decoded) == 32:
            return decoded
        if len(value) == 32:
            return value
        raise ValueError(
            "Backup encryption keys must be 32 bytes or base64-encoded 32 bytes"
        )

    def backup_encryption_keys(self) -> list[bytes]:
        values: list[bytes] = []
        if self.backup_encryption_key_file is not None:
            values.append(self.backup_encryption_key_file.read_bytes().strip())
        elif self.backup_encryption_key is not None:
            values.append(self.backup_encryption_key.get_secret_value().encode())
        values.extend(path.read_bytes().strip() for path in self.backup_encryption_previous_key_files)
        values.extend(
            key.get_secret_value().encode()
            for key in self.backup_encryption_previous_keys
        )
        return [self._backup_key_bytes(value) for value in values]


@lru_cache
def get_settings() -> Settings:
    return Settings()
