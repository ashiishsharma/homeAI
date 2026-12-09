"""Runtime configuration, loaded from the environment or a local .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SYSTEM_PROMPT = (
    "You are a voice assistant speaking through an Amazon Echo. "
    "Answer the question fully and completely; do not abbreviate or cut yourself short. "
    "Write plain spoken prose, because every character you write is read aloud: "
    "no markdown, no bullet points, no code, no emoji, no URLs. "
    "If you are unsure about something, say so."
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Alexa -----------------------------------------------------------
    # The skill's application ID. Leave empty ONLY for local testing; in
    # production this is what stops a stranger who found the tunnel from
    # driving the GPU with a hand-rolled Alexa envelope.
    skill_id: str = ""
    verify_requests: bool = True
    # Shared secret carried as the last path segment of the skill endpoint,
    # e.g. https://alexa.example.com/alexa/<token>. Alexa does not allow
    # custom request headers, so the path is the only place a caller-supplied
    # secret can ride. Checked before signature verification, which is the
    # point: it rejects junk traffic without paying for a cert fetch and an
    # RSA verify. Empty disables the requirement.
    endpoint_token: str = ""

    # --- Queue -----------------------------------------------------------
    redis_url: str = "redis://redis:6379/0"
    # How long a finished answer waits for the user to come back for it.
    # Generous because a long answer is delivered over several turns.
    result_ttl_s: int = 1800

    # --- Alexa turn budgets ----------------------------------------------
    # How long a turn may block waiting for the worker before it defers to
    # the next turn. Must stay comfortably under Alexa's ~8s limit; this is
    # a UX knob now, not a correctness one.
    first_wait_s: float = 5.5
    followup_wait_s: float = 5.5
    progressive_response: bool = True
    # How long the plain /chat endpoint blocks for an answer. LAN callers are
    # not subject to Alexa's ~8s limit, so this is generous: it exists to stop
    # a wedged request holding a connection forever, nothing more.
    lan_wait_s: float = 300.0
    # Alexa rejects a response whose speech exceeds 8000 characters, so a
    # long answer is spoken across turns. Headroom left for the reprompt.
    speech_chunk_chars: int = 6000

    # --- LLM (FreeLLMAPI) -------------------------------------------------
    # The standalone FreeLLMAPI stack, reached through the host because it is
    # a separate compose project: compose maps host.docker.internal to the
    # host via `extra_hosts: host-gateway`.
    llm_url: str = "http://host.docker.internal:3001/v1"
    # FreeLLMAPI's unified key, from its dashboard's Keys page. Without it
    # every request is rejected with 401.
    llm_api_key: str = ""
    # "auto:smart" ranks every enabled model for answer quality and fails
    # over between them as free quotas run out.
    llm_model: str = "auto:smart"

    # --- Ollama ----------------------------------------------------------
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.2:3b"
    # Bounded by VRAM, not by latency: the KV cache has to fit alongside the
    # weights in what the desktop and AgentDVR leave behind.
    num_ctx: int = 4096
    # -1 is Ollama's "generate until the model stops". Answers are never
    # cut short; length is handled by chunking the speech, not by capping
    # generation.
    num_predict: int = -1
    # How many layers to put on the GPU; 99 means "all of them". This is a
    # correction, not a tuning knob. Left to itself Ollama's offload
    # estimator under-commits on the P2000 — measured on the ZBook it ran
    # 22% of the model on CPU while 1.3 GB of VRAM sat unused. It is
    # conservative because the card also drives a display. Lower this only
    # if the model genuinely stops fitting.
    num_gpu: int = 99
    connect_timeout_s: float = 2.0

    # --- Worker ----------------------------------------------------------
    # Backstop against a wedged generation holding the single worker slot.
    # Not a UX deadline: nobody is blocked on it, so it is deliberately far
    # longer than any real answer should take.
    job_budget_s: float = 600.0
    queue_poll_s: int = 5

    # --- Web search (requirement #4) -------------------------------------
    search_enabled: bool = True
    search_budget_s: float = 5.0
    search_results: int = 3

    # --- Conversation ----------------------------------------------------
    history_turns: int = 3
    history_ttl_s: int = 3600
    system_prompt: str = DEFAULT_SYSTEM_PROMPT

    @property
    def keep_alive(self) -> int:
        """Pin the model in VRAM; a cold load costs more than a whole turn.

        Must stay a JSON *number*. Ollama decodes this field into a Go
        duration: a number is read as seconds, and any negative value means
        "never evict". A string goes through time.ParseDuration instead,
        which rejects "-1" outright for having no unit -- the whole request
        then fails with 400 and the model is never loaded at all.
        """
        return -1


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
