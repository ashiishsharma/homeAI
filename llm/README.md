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
can use it directly, without going out through the tunnel. They cannot use
the Alexa route — that requires an Amazon request signature — so there is a
plain endpoint gated by the same token:

```bash
curl -s http://zbook.lan:8080/chat/$ENDPOINT_TOKEN \
  -H 'Content-Type: application/json' \
  -d '{"utterance": "how long should I boil an egg"}'

# {"answer": "...", "seconds": 12.4}
```

It blocks until the worker finishes (up to `LAN_WAIT_S`, default 300s) and
returns the complete answer — no chunking, since only Alexa has a speech
length limit. Pass a `"session"` string to get multi-turn context:

```bash
curl -s http://zbook.lan:8080/chat/$ENDPOINT_TOKEN \
  -d '{"utterance": "and for a soft yolk?", "session": "kitchen"}'
```

Requests share the single queue and worker with Alexa, so a LAN call made
while Alexa is mid-question waits its turn. Answers are formatted for speech
(no markdown or URLs) because the same worker serves both.

## Development

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
```

Tests are hermetic — `respx` fakes Ollama and `fakeredis` fakes Redis, so no
GPU, model, or running service is needed.
