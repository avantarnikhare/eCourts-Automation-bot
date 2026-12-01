from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://ecourts:ecourts@localhost:5432/ecourts"
    storage_dir: Path = Path("storage")
    cors_origins: str = "http://localhost:3000"

    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    @property
    def allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def storage_path(self) -> Path:
        path = self.storage_dir if self.storage_dir.is_absolute() else PROJECT_ROOT / self.storage_dir
        return path.resolve()


settings = Settings()
