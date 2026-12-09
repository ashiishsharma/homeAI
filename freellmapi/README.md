# freellmapi

A standalone [FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi) for the home network: one OpenAI-compatible endpoint in front of the free tiers of many cloud LLM providers, failing over between them when one is rate-limited or down.

This stack is deliberately independent. It belongs to no other project in this repository, it has no knowledge of any consumer, and it keeps running whether or not anything is calling it. A consumer is configured with three values and nothing else:

| Setting | Value |
|---|---|
| Base URL from the LAN | `http://<zbook>:3001/v1` |
| Base URL from a container in another compose project on the ZBook | `http://host.docker.internal:3001/v1`, with `extra_hosts: ["host.docker.internal:host-gateway"]` on that service |
| Key | the unified key from the dashboard's Keys page, sent as `Authorization: Bearer <key>` |
| Model | `auto:smart`, `auto:fast`, `auto`, or a fixed catalog id |

**Privacy:** every prompt sent here leaves the house and goes to whichever third-party provider the router picks. Each provider's own data handling applies.

## First start

On the ZBook, from this directory:

```bash
cp .env.example .env
sed -i "s/^ENCRYPTION_KEY=.*/ENCRYPTION_KEY=$(openssl rand -hex 32)/" .env
ss -ltn | grep -E ':3001\b'          # must print nothing: the port has to be free
docker compose up -d
docker compose ps                    # STATUS should reach "healthy"
```

**Keep a copy of `ENCRYPTION_KEY` somewhere safe, outside this machine.** It encrypts every provider key in the database. Without it, a backup can't be restored.

## Create the account and the key

Because port 3001 is published on the LAN, creating the first account needs a one-time setup code. That stops anyone else on the network from claiming a fresh install. The code is printed in the logs while no account exists:

```bash
docker compose logs freellmapi | grep -i "setup code"
```

1. Open `http://<zbook>:3001` and create the admin account with that code.
2. **Keys page:** copy the unified API key. Consumers use it, and no provider key ever leaves this container.
3. **Providers:** add an API key for each provider you sign up to. Notes on their terms, from FreeLLMAPI's own review:
   - **Cohere: don't add it.** Its terms forbid personal and household use.
   - **Google and NVIDIA: use with caution.** Google's free terms narrowed to professional use in March 2026, and NVIDIA's trial terms say "evaluation only".
   - Most others are rated likely fine. The general rules are one account per provider, no reselling, and no sharing the endpoint with other people.

## Check it

```bash
KEY=<the unified key>
curl -s -H "Authorization: Bearer $KEY" localhost:3001/v1/models | head -c 400; echo
curl -s -i localhost:3001/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"model":"auto:smart","messages":[{"role":"user","content":"Say hello in one sentence."}]}' \
  | grep -iE '^x-routed-via|"content"'
```

The `X-Routed-Via` header names the provider and model that answered.

## Backup and restore

The named volume holds the SQLite database: the account, the unified key and the encrypted provider keys.

```bash
mkdir -p backups
docker compose stop        # a live SQLite database can't be copied consistently
docker run --rm -v freellmapi_freellmapi-data:/data -v "$PWD/backups":/backup alpine \
  tar czf /backup/freellmapi-$(date +%F).tgz -C /data .
docker compose start
```

Every consumer gets connection errors for the few seconds it's stopped.

To restore, stop the stack, extract the archive into the same volume, and start it again **with the same `ENCRYPTION_KEY`**. `backups/` is gitignored.

## Upgrade

The image is pinned in `compose.yaml` and is never `:latest`. Upstream releases almost daily, and every consumer depends on this routing layer. To upgrade:

1. Pick a release from the upstream releases page and change the tag in `compose.yaml`.
2. Run `docker compose pull && docker compose up -d`.

Back up first. The database migrates forward on start.

## Security

- **Never route port 3001 through the Cloudflare tunnel.** FreeLLMAPI is single-user, guarded only by the dashboard login and the unified key, and its own docs say not to expose it to the internet. It's meant for the LAN only.
- Setting `HOST_BIND=127.0.0.1` in `.env` would hide it from the LAN. It would also cut off consumers in other compose projects, which reach it through the host.
- Upstream's optional Watchtower self-updater is left out on purpose. It mounts the Docker socket, which gives it root-equivalent access to the host.
