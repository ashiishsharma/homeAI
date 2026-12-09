# advanced-home-ai

An Alexa voice agent, invoked as **"advanced home ai"**. Alexa does speech-to-text and text-to-speech; capable cloud language models do the thinking, reached through a standalone [FreeLLMAPI](../freellmapi/README.md) that pools the free tiers of many providers and fails over between them; a Cloudflare tunnel connects Alexa to this service.

**Questions and the last few exchanges of history are sent to third-party AI providers** to be answered. Nothing else about you is.

API, worker and Redis run under Docker Compose on the ZBook. FreeLLMAPI and cloudflared run there too, as separate stacks this project doesn't manage.

## Setup on the ZBook

`deploy/DEPLOY.md` is the full runbook, with the ordering constraints and checks. In short:

```bash
# 0. FreeLLMAPI must already be running, with provider keys added and a
#    unified key created: see ../freellmapi/README.md.

# 1. Configuration.
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # a NEW ENDPOINT_TOKEN
$EDITOR .env          # SKILL_ID, the token above, and LLM_API_KEY from FreeLLMAPI

# 2. Bring up api, worker and redis.
docker compose up -d --build
docker compose logs -f worker      # "worker ready, answering via ..." and no LLM_API_KEY error

# 3. Wire up the cloudflared container that is already running here.
#    Merge the ingress rule from deploy/cloudflared-ingress.yml into its
#    config (a NEW hostname, pointing at port 8081), then restart it.
```

Then upload `alexa/interaction-model.json` in the Alexa developer console and point the skill endpoint at `https://advanced-ai.example.com/alexa/<ENDPOINT_TOKEN>`.

Requests are gated twice: the path token first (cheap), then Amazon's request signature. Alexa cannot send custom headers, which is why the token lives in the path rather than an `Authorization` header.

## Calling it from the LAN

The API is published on `0.0.0.0:8081` so other services on the home network can use it directly, without going out through the tunnel. They can't use the Alexa route, because that needs an Amazon request signature, which nothing on the LAN can produce. So there is a plain endpoint gated by the same token.

Below, replace `zbook.lan` with whatever the ZBook resolves as on your network.

### `POST /chat/<ENDPOINT_TOKEN>`

Ask a question and get the whole answer back. Request body:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `utterance` | string | yes | The question. Must be non-empty. |
| `session` | string | no | Conversation key. Reuse it across calls for multi-turn context; omit it for one-shot questions. |

```bash
curl -s http://zbook.lan:8081/chat/$ENDPOINT_TOKEN \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "how long should I boil an egg"}'

# {"answer": "...", "seconds": 3.1}
```

Pass a `session` to keep context, the same way an Alexa session does:

```bash
curl -s http://zbook.lan:8081/chat/$ENDPOINT_TOKEN \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "and for a soft yolk?", "session": "kitchen"}'
```

Responses:

| Status | Body | When |
|---|---|---|
| 200 | `{"answer": "...", "seconds": 3.1}` | Normal. `seconds` is wall-clock time, including any time spent queued. If the AI service failed, `answer` is "The AI service isn't available right now…". |
| 422 | FastAPI validation error | `utterance` missing or empty. |
| 504 | `{"detail": "timed out waiting for the model", "job_id": "..."}` | The worker did not finish within `LAN_WAIT_S`. Grep the worker log for that `job_id`. |
| 404 | `{"detail": "not found"}` | Wrong or missing token. See below. |

**It blocks** until the worker finishes, up to `LAN_WAIT_S` (default 300s), and returns the complete answer. There's no chunking here, since only Alexa imposes an 8000-character speech limit.

**Requests share the single queue and worker with Alexa**, so a LAN call made while Alexa is mid-question waits its turn, and the other way round.

**Answers are formatted for speech** (no markdown, no URLs), because the same worker serves both front doors and doesn't know who asked.

**Conversation history is separate from Alexa's.** This route keys history by the `session` string you supply, and the Alexa route keys it by Amazon user id. Either way history keeps the last `HISTORY_TURNS` exchanges (default 3) and expires after `HISTORY_TTL_S` (default 1 hour).

### `GET /health`

The only unauthenticated route. It reports whether Redis is reachable and nothing else.

```bash
curl -s http://zbook.lan:8081/health
# {"status": "ok", "redis": true}       -> 200
# {"status": "degraded", "redis": false} -> 503
```

### Authentication, and why 404

Both routes take the token as the last path segment, compared with `secrets.compare_digest`. A wrong token returns **404, not 401**, because a 401 would confirm to a scanner that it had found the right path. For the same reason, the bare `POST /chat` also returns 404 whenever a token is configured.

The token is the **only** gate on `/chat`: unlike the Alexa route, there's no signature to verify. That is why `/chat` is deliberately not routed through the tunnel. The ingress rule in `deploy/cloudflared-ingress.yml` matches only `^/alexa/[A-Za-z0-9_-]+$`.

## Development

```bash
python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
```

Tests are hermetic: `respx` fakes FreeLLMAPI and `fakeredis` fakes Redis, so no key, network or running service is needed.
