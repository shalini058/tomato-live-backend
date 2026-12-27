
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    app_name: str = "Tomato Live"

    database_url: str
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expiry_minutes: int = 1440

    enable_eval_hooks: bool = False

    payment_webhook_secret: str

    rider_offline_seconds: int = 60
    offer_expiry_seconds: int = 30
    dispatch_radius_km: float = 10.0

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore"
    )


settings = Settings()
