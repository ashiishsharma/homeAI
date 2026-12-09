# alexa-ollama

A self-hosted voice agent: Alexa does speech-to-text and text-to-speech, a
local Ollama model does the thinking, and a Cloudflare tunnel connects them.
Nothing is sent to a hosted LLM.

Ollama runs natively on the ZBook so it can reach the GPU. Everything else —
API, worker, Redis, tunnel — runs under Docker Compose.

## Setup on the ZBook

```bash
# 1. Ollama, natively, with the GPU.
curl -fsSL https://ollama.com/install.sh | sh
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo cp deploy/ollama-override.conf /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart ollama
ollama pull llama3.2:3b
ollama ps          # confirm it is resident and not spilling to CPU

# 2. Configuration.
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # ENDPOINT_TOKEN
$EDITOR .env                              # paste the real SKILL_ID and token

# 3. Bring up api, worker and redis.
docker compose up -d --build
docker compose logs -f worker

# 4. Wire up the cloudflared container that is already running here.
#    It stays on its own network and reaches api through the published port.
#    Merge the ingress rule from deploy/cloudflared-ingress.yml into its
#    config, then restart it.
```

Then upload `alexa/interaction-model.json` in the Alexa developer console and
point the skill endpoint at `https://alexa.example.com/alexa/<ENDPOINT_TOKEN>`.

Requests are gated twice: the path token first (cheap), then Amazon's request
signature. Alexa cannot send custom headers, which is why the token lives in
the path rather than an `Authorization` header.

Neither Ollama nor cloudflared is managed by this compose project: both
already run on the ZBook.

## Calling it from the LAN

The API is published on `0.0.0.0:8080` so other services on the home network
can use it directly, without going out through the tunnel. They cannot use the
Alexa route — that requires an Amazon request signature, which nothing on the
LAN can produce — so there is a plain endpoint gated by the same token.

Substitute whatever the ZBook resolves as on your network for `zbook.lan`
below.

### `POST /chat/<ENDPOINT_TOKEN>`

Ask a question and get the whole answer back. Request body:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `utterance` | string | yes | The question. Must be non-empty. |
| `session` | string | no | Conversation key. Reuse it across calls for multi-turn context; omit it for one-shot questions. |

```bash
curl -s http://zbook.lan:8080/chat/$ENDPOINT_TOKEN \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "how long should I boil an egg"}'

# {"answer": "...", "seconds": 12.4}
```

Pass a `session` to keep context, the same way an Alexa session does:

```bash
curl -s http://zbook.lan:8080/chat/$ENDPOINT_TOKEN \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "and for a soft yolk?", "session": "kitchen"}'
```

Responses:

| Status | Body | When |
|---|---|---|
| 200 | `{"answer": "...", "seconds": 12.4}` | Normal. `seconds` is wall-clock, including any time spent queued. |
| 422 | FastAPI validation error | `utterance` missing or empty. |
| 504 | `{"detail": "timed out waiting for the model", "job_id": "..."}` | The worker did not finish within `LAN_WAIT_S`. Grep the worker log for that `job_id`. |
| 404 | `{"detail": "not found"}` | Wrong or missing token — see below. |

**It blocks** until the worker finishes, up to `LAN_WAIT_S` (default 300s), and
returns the complete answer. There is no chunking here: only Alexa imposes an
8000-character speech limit. That makes it convenient for scripts and awkward
for anything with a short HTTP timeout of its own.

**Requests share the single queue and worker with Alexa**, so a LAN call made
while Alexa is mid-question waits its turn, and vice versa. That is intended —
there is only one GPU.

**Answers are formatted for speech** (no markdown, no URLs), because the same
worker serves both front doors and does not know who asked. If a LAN consumer
ever needs raw text, that formatting decision has to move out of the worker and
onto the caller.

**Conversation history is separate from Alexa's.** This route keys history by
the `session` string you supply; the Alexa route keys it by Amazon user id. So
an Echo conversation and a `curl` conversation never share context, even for
the same person. Either way history keeps the last `HISTORY_TURNS` exchanges
(default 3) and expires after `HISTORY_TTL_S` (default 1 hour).

### `GET /health`

The only unauthenticated route. Discloses whether Redis is reachable and
nothing else.

```bash
curl -s http://zbook.lan:8080/health
# {"status": "ok", "redis": true}       -> 200
# {"status": "degraded", "redis": false} -> 503
```

`degraded` means the API is up but nothing can be queued, so both front doors
are effectively down.

### Authentication, and why 404

Both routes take the token as the last path segment rather than a header,
because Alexa cannot send custom headers and the two paths share the scheme.
The token is compared with `secrets.compare_digest`.

A wrong token returns **404, not 401** — a 401 would confirm to a scanner that
it had found the right path and needed only the credential. For the same
reason, the untokenised `POST /chat` also returns 404 whenever a token is
configured, so it cannot be used as a way around the check.

Note that the token is the **only** gate on `/chat`; unlike the Alexa route
there is no signature to verify. Anyone on the LAN holding it has unrestricted
use of the GPU, which is why `/chat` is deliberately not routed through the
tunnel — the ingress rule in `deploy/cloudflared-ingress.yml` matches only
`^/alexa/[A-Za-z0-9_-]+$`. Loosening that path pattern would publish this
endpoint to the internet.

## Development

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
```

Tests are hermetic — `respx` fakes Ollama and `fakeredis` fakes Redis, so no
GPU, model, or running service is needed.
