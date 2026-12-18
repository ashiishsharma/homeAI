# homebox

A standalone [Homebox](https://github.com/sysadminsmedia/homebox) stack: the self-hosted inventory that the **Home Box AI integration** Alexa skill (`../homebox-alexa/`) reads and writes. Its web UI is where places are set up and mistakes are fixed.

It runs on the **GL752VW**, published on port **3100**, and is reachable **on the LAN only**. It's never routed through a tunnel in stage 1. **This is the first data in the setup that can't be rebuilt**, so the nightly backup below isn't optional.

The image is pinned to `ghcr.io/sysadminsmedia/homebox:0.27.1`, never `:latest`, because `homebox-alexa` is written against that version's API.

## Deploy

On the GL752VW:

```bash
ss -ltn | grep -E ':3100\b'        # must print nothing
cd ~/Workspace/homeAI/homebox
cp .env.example .env
openssl rand -base64 48            # -> HBOX_AUTH_API_KEY_PEPPER
$EDITOR .env
chmod 600 .env
docker compose up -d
docker compose logs -f homebox
```

**Keep a copy of the pepper somewhere safe**, such as a password manager. It isn't in the data volume. Changing or losing it invalidates every API key, including the skill's.

## The Household Account

1. Set `HBOX_OPTIONS_ALLOW_REGISTRATION=true` in `.env` and run `docker compose up -d`.
2. Open `http://<gl752vw-lan-address>:3100` and register the household account.
3. Set it back to `false`, then run `docker compose up -d` again. Use `up -d`, **not `restart`**: a restarted container keeps its old environment, so registration would stay open.

## Places

Create the household's places in the web UI as **locations**. They nest, for example:

- Kitchen › Refrigerator
- Kitchen › Pantry
- Kitchen › Kitchen rack
- Bedroom › Almirah › Top shelf
- Guest room › Almirah
- Attic

Home Box AI integration matches what you say against these names. "Fridge" finds Refrigerator, and "kitchen" covers everything inside it. Two places sharing a name (the two almirahs) get a which-one question. Home Box AI integration never creates a place on its own; it asks before adding one you name that doesn't exist.

## The Skill's API Key

The skill authenticates with an `hb_…` API key. **Keys expire after 30 days** unless created with an explicit `expiresAt`, so create it with a far-future one:

```bash
read -rp 'Homebox email: ' HB_USER; read -rsp 'Homebox password: ' HB_PASS; echo
SESSION=$(curl -s http://localhost:3100/api/v1/users/login \
  -H 'Content-Type: application/json' \
  -d "{\"username\": \"$HB_USER\", \"password\": \"$HB_PASS\"}" |
  python3 -c 'import json,sys; t=json.load(sys.stdin)["token"]; print(t if t.startswith("Bearer ") else "Bearer " + t)')

curl -s http://localhost:3100/api/v1/users/self/api-keys \
  -H "Authorization: $SESSION" -H 'Content-Type: application/json' \
  -d '{"name": "home-box-skill", "expiresAt": "2036-01-01T00:00:00Z"}'
```

The reply's `token` is shown **once**. Put it in `../homebox-alexa/.env` as `HOMEBOX_API_KEY`, then run `docker compose up -d` there.

The same session can list and delete keys:

```bash
curl -s http://localhost:3100/api/v1/users/self/api-keys -H "Authorization: $SESSION"
curl -s -X DELETE http://localhost:3100/api/v1/users/self/api-keys/<id> -H "Authorization: $SESSION"
unset HB_PASS SESSION
```

**Renew before it expires.** When the key lapses, every Home Box AI integration turn says "I can't reach the inventory right now". To rotate:

1. create a new key;
2. put it in `../homebox-alexa/.env` and run `docker compose up -d` there;
3. delete the old key by its `id`.

## Backups

`backup.sh` stops Homebox, tars its data volume onto the USB disk as `homebox-YYYYmmdd-HHMMSS.tgz`, and starts Homebox again, even if the copy fails. It deletes archives older than 30 days. It refuses to run if the target isn't on a mounted disk, so an unplugged USB disk fails loudly instead of quietly filling the root disk.

Homebox is down for the few seconds the copy takes, so schedule it at night. In the crontab of a user who can run `docker` (`crontab -e`):

```cron
30 3 * * * $HOME/Workspace/homeAI/homebox/backup.sh /media/<user>/<usb-disk>/homebox-backups >> $HOME/homebox-backup.log 2>&1
```

Run it once by hand first and check that the archive appears.

## Restore, and Testing It

A backup that has never been restored isn't a backup. **Test a restore** into a scratch volume and a throwaway container on a spare port, without touching the real one:

```bash
cd ~/Workspace/homeAI/homebox
ARCHIVE=$(ls -t /media/<user>/<usb-disk>/homebox-backups/homebox-*.tgz | head -1)

docker volume create homebox-restore-test
docker run --rm -v homebox-restore-test:/data \
  -v "$(dirname "$ARCHIVE")":/backup:ro \
  alpine:3 tar xzf "/backup/$(basename "$ARCHIVE")" -C /data
docker run -d --name homebox-restore-test -p 3199:7745 --env-file .env \
  -v homebox-restore-test:/data ghcr.io/sysadminsmedia/homebox:0.27.1

# The skill's key works too, because .env carries the same pepper:
curl -s -H "Authorization: Bearer <HOMEBOX_API_KEY>" \
  'http://localhost:3199/api/v1/entities?page=1&pageSize=5'
```

Check that the items and places are there: in that output, or by logging in at `http://<gl752vw-lan-address>:3199`. Then clean up:

```bash
docker rm -f homebox-restore-test
docker volume rm homebox-restore-test
```

**A real restore** deletes the live volume's contents and unpacks an archive in their place. Run `backup.sh` first, so the state you're replacing can be got back. That makes today's archive the newest, so name the one to restore in full rather than taking the latest:

```bash
cd ~/Workspace/homeAI/homebox
./backup.sh
ARCHIVE=/media/<user>/<usb-disk>/homebox-backups/homebox-<date>.tgz
VOLUME=$(docker volume ls -q --filter label=com.docker.compose.project=homebox \
  --filter label=com.docker.compose.volume=homebox-data)

# One chained command: nothing is deleted unless the archive exists and
# reads cleanly and the volume was found.
test -f "$ARCHIVE" && test -n "$VOLUME" && tar tzf "$ARCHIVE" > /dev/null \
  && docker compose stop homebox \
  && docker run --rm -v "$VOLUME":/data -v "$(dirname "$ARCHIVE")":/backup:ro alpine:3 \
       sh -c "find /data -mindepth 1 -delete && tar xzf '/backup/$(basename "$ARCHIVE")' -C /data"
docker compose start homebox
```

If the chained command prints nothing and Homebox still shows the old data, one of the checks failed: run `echo "$ARCHIVE $VOLUME"` and `tar tzf "$ARCHIVE" | head` to see which.

## Upgrading

1. Read the release notes for every version between the pinned tag and the new one, looking for API changes. `homebox-alexa/src/homebox_alexa/homebox.py` depends on the entities API's exact shape. v0.26, for example, replaced `/items` and `/locations` with `/entities`.
2. Run `backup.sh` by hand.
3. Bump the tag in `compose.yaml` and run `docker compose up -d`.
4. Check Home Box AI integration still lists a place and finds an item, by voice or with `curl /parse` and a find.
