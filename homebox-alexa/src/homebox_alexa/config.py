"""Runtime configuration, loaded from the environment or a local .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Alexa -----------------------------------------------------------
    # The skill's application ID. Leave empty ONLY for local testing; in
    # production this is what stops a stranger who found the tunnel from
    # driving the inventory with a hand-rolled Alexa envelope.
    skill_id: str = ""
    verify_requests: bool = True
    # Shared secret carried as the last path segment of the skill endpoint,
    # e.g. https://homebox.example.com/alexa/<token>. Alexa does not allow
    # custom request headers, so the path is the only place a secret can
    # ride. Checked before signature verification, which is the point: it
    # drops junk traffic without paying for a cert fetch and an RSA verify.
    # Empty disables the requirement.
    endpoint_token: str = ""

    # --- Queue -----------------------------------------------------------
    redis_url: str = "redis://redis:6379/0"
    # How long a parse result waits for the turn (or "continue") that
    # collects it. Parse results are small and short-lived.
    result_ttl_s: int = 600
    # How long the next launch can still say what a session left unsaved
    # when it ended unanswered. Finishing it is offered only while the
    # parse result is still kept (result_ttl_s); after that, the launch just
    # says what wasn't saved.
    unsaved_ttl_s: int = 86400
    # How long the worker blocks on an empty queue before polling again,
    # and how long it waits after a queue error before retrying.
    queue_poll_s: int = 5

    # --- Alexa turn budgets ----------------------------------------------
    # How long a turn may block waiting for the worker before it says "say
    # continue". Must stay comfortably under Alexa's ~8s limit; a UX knob,
    # not a correctness one: missing it costs an extra exchange, never a
    # failed invocation.
    first_wait_s: float = 5.5
    followup_wait_s: float = 5.5
    progressive_response: bool = True
    # "One moment" is said only when the model hasn't answered within this
    # long, so a fast model answers without it.
    progressive_after_s: float = 1.5
    # How long POST /parse blocks for a result. LAN callers are not bound by
    # Alexa's limit; this outlasts job_budget_s so a slow engine under test
    # still gets reported rather than cut off.
    lan_wait_s: float = 150.0

    # --- Model (the M1 Pro's FreeLLMAPI) ---------------------------------
    # e.g. http://<m1-lan-address>:3001/v1. Empty means not configured: the
    # worker says so loudly at startup and every sentence fails.
    llm_url: str = ""
    # FreeLLMAPI's unified key, from its dashboard's Keys page.
    llm_api_key: str = ""
    # Any FreeLLMAPI model id. The default is the M1's local Ollama model
    # registered as a custom provider; use the exact id /v1/models lists.
    # Switching to a cloud engine for testing is a change here, not in code.
    llm_model: str = "custom:qwen2.5:7b"
    # FreeLLMAPI is on the LAN, so a slow connect means it is down.
    connect_timeout_s: float = 3.0
    # Backstop against a wedged model call holding the single worker slot.
    # Matches FreeLLMAPI's own 120s timeout for custom providers.
    job_budget_s: float = 120.0

    # --- Homebox ---------------------------------------------------------
    # Homebox is a separate compose project on the same host, reached
    # through its published port.
    homebox_url: str = "http://host.docker.internal:3100"
    # An hb_... API key, created with a far-future expiresAt (keys expire
    # after 30 days by default).
    homebox_api_key: str = ""
    # Homebox calls happen inside an Alexa turn, so each one is kept short.
    homebox_timeout_s: float = 3.0

    # --- Speech ----------------------------------------------------------
    # How many available items a place listing names before "and N more".
    list_limit: int = 12


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
