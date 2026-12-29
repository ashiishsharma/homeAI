"""Runtime configuration, loaded from the environment or a local .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Alexa -----------------------------------------------------------
    # The skill's application ID. Leave empty ONLY for local testing; in
    # production this is what stops a stranger who found the tunnel from
    # switching the geyser with a hand-rolled Alexa envelope.
    skill_id: str = ""
    verify_requests: bool = True
    # Shared secret carried as the last path segment of the skill endpoint,
    # e.g. https://homeswitch.example.com/alexa/<token>. Alexa does not allow
    # custom request headers, so the path is the only place a secret can
    # ride. Checked before signature verification, which is the point: it
    # drops junk traffic without paying for a cert fetch and an RSA verify.
    # Empty disables the requirement.
    endpoint_token: str = ""

    # --- openHAB ---------------------------------------------------------
    # openHAB runs on the same host in its own compose project, reached
    # through the host (compose maps host.docker.internal to it).
    openhab_url: str = "http://host.docker.internal:8080"
    # An openHAB API token (profile -> API Tokens), sent as a Bearer token.
    openhab_token: str = ""
    # Each call happens inside an Alexa turn (~8 s), and a switch makes two.
    openhab_timeout_s: float = 3.0


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
