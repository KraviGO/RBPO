from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class BillingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRANSCRIBO_", hide_input_in_errors=True)

    payment_webhook_secret: SecretStr | None = Field(default=None, repr=False)
    payment_provider_url: str = "http://127.0.0.1:8081"
    payment_return_url: str = "http://127.0.0.1:8000/billing/return"
    pro_price_minor: int = Field(default=29900, gt=0)
    pro_currency: str = Field(default="RUB", min_length=3, max_length=3)
    pro_period_days: int = Field(default=30, gt=0)
    payment_signature_tolerance_seconds: int = Field(default=300, gt=0)
    # A provider notification is a few hundred bytes; larger bodies are rejected unread.
    payment_webhook_max_bytes: int = Field(default=16 * 1024, gt=0)

    def webhook_secret(self) -> bytes | None:
        if self.payment_webhook_secret is None:
            return None
        value = self.payment_webhook_secret.get_secret_value()
        return value.encode() if len(value) >= 32 else None


@lru_cache
def billing_settings() -> BillingSettings:
    return BillingSettings()
