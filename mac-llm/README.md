# mac-llm

A runbook, with no code, for running the **M1 Pro** (16-inch 2021 MacBook Pro, 16 GB) as the home's model server:

- **Ollama runs natively**, serving a local model on the LAN.
- **The M1's own FreeLLMAPI** puts that model, and any cloud engine it offers, behind one OpenAI-compatible endpoint.

Nothing here is tied to one consumer. Today the only consumer is the Home Box AI integration skill (`../homebox-alexa/`), which sets `LLM_URL`, `LLM_API_KEY` and `LLM_MODEL` from what this runbook produces.

The M1 stays at home permanently as a server. Real addresses and hostnames stay out of this file, because the repository is public. `<m1-lan-address>` below is its fixed LAN address.

## 1. Ollama

**Install it natively**, from <https://ollama.com/download> (the macOS app), not in Docker. Docker on macOS can't use the Apple GPU, and the model would run on the CPU.

Ollama listens only on `127.0.0.1` by default, and unloads an idle model after five minutes. A cold load takes longer than an Alexa turn, so set both from `launchctl`, which is where the macOS app reads its environment:

```bash
launchctl setenv OLLAMA_HOST 0.0.0.0
launchctl setenv OLLAMA_KEEP_ALIVE -1
```

Then quit Ollama from the menu bar and start it again.

`launchctl setenv` doesn't survive a reboot. A LaunchAgent re-runs it at every login:

```bash
cat > ~/Library/LaunchAgents/local.ollama-env.plist <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>local.ollama-env</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>launchctl setenv OLLAMA_HOST 0.0.0.0; launchctl setenv OLLAMA_KEEP_ALIVE -1</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
</dict>
</plist>
EOF
launchctl load ~/Library/LaunchAgents/local.ollama-env.plist
```

If Ollama happens to start before the agent has run, it comes up on `127.0.0.1`. The check below catches that; quit and reopen Ollama to fix it.

Pull the model and load it:

```bash
ollama pull qwen2.5:7b
curl -s http://127.0.0.1:11434/api/generate -d '{"model": "qwen2.5:7b", "keep_alive": -1}'
ollama ps          # qwen2.5:7b, UNTIL "Forever"
```

Verify **from another machine** on the LAN:

```bash
curl -s http://<m1-lan-address>:11434/api/tags
```

**Ollama on the LAN has no authentication.** Anything on the home network can use the model. That's an accepted choice for a stack you control. Never forward or tunnel port 11434.

## 2. Power, Network and Restarts

The M1 has to keep serving on power, unattended:

```bash
sudo pmset -c sleep 0          # never idle-sleep on power
sudo pmset -c disksleep 0
sudo pmset -a autorestart 1    # start up again after a power cut
pmset -g                       # check
```

**None of those stops a MacBook sleeping when its lid is closed.** Pick one:

- **Leave the lid open.** The simplest, and it keeps the vents clear. Turn the display brightness down, or let the display sleep (`sudo pmset -c displaysleep 1`), which doesn't stop serving.
- **Clamshell mode.** macOS stays awake with the lid closed only while it's on power *and* has an external display connected. Apple's instructions also list a keyboard or mouse. A headless dummy HDMI plug is the usual stand-in for a display.
- **`sudo pmset -a disablesleep 1`.** Undocumented, but it stops all sleep, lid included. It also stops the Mac sleeping in a bag, so undo it (`sudo pmset -a disablesleep 0`) if the M1 ever leaves the house.

Whichever you choose, **close the lid and check from another machine**: `curl http://<m1-lan-address>:11434/api/tags` a minute later.

- **Ollama as a login item.** The app adds itself by default. Check *System Settings → General → Login Items*. The same goes for Docker Desktop, if FreeLLMAPI runs in it.
- **Automatic login** (*System Settings → Users & Groups → Automatically log in as*). **With FileVault on, this isn't available, and nothing runs after a reboot or power cut until someone logs in at the M1.** Either accept that, and log in after every outage, or turn FileVault off on this machine. Its disk then isn't encrypted at rest.
- **A fixed IP**: a DHCP reservation for the M1's MAC address in the router. Consumers address it by that IP.
- **The macOS firewall** (*System Settings → Network → Firewall → Options*): allow incoming connections for Ollama, and for Docker Desktop or FreeLLMAPI, depending on how it runs.
- **Wired Ethernet** if possible, through an adapter. Wi-Fi works, but adds latency and drops.

After a reboot, check `ollama ps` (the model loads on its first request, then stays) and the two `curl` checks.

## 3. Register Ollama in the M1's FreeLLMAPI

The M1's FreeLLMAPI is its own install, separate from the ZBook's (`../freellmapi/` documents that one; the setup is the same). Consumers reach it at `http://<m1-lan-address>:3001/v1` with its **unified key**, from the dashboard's Keys page.

In the dashboard, add a **custom provider** (*Keys → Custom provider*):

- **Base URL**:
  - `http://host.docker.internal:11434/v1` if FreeLLMAPI runs in Docker Desktop. A container's `127.0.0.1` is the container itself.
  - `http://127.0.0.1:11434/v1` if it runs natively.
- **Model**: `qwen2.5:7b`.

**`FREEAPI_BLOCK_PRIVATE_PROVIDER_URLS` must be off** (unset or `false`) in FreeLLMAPI's environment. When it's on, FreeLLMAPI refuses provider URLs on private addresses, which is exactly what a local Ollama is.

Then read the model's id as FreeLLMAPI names it. That exact string is what a consumer puts in its model setting (for Home Box AI integration, `LLM_MODEL`, typically `custom:qwen2.5:7b`):

```bash
KEY=<the unified key>
curl -s -H "Authorization: Bearer $KEY" http://<m1-lan-address>:3001/v1/models
```

**Port 3001 stays LAN-only and is never tunnelled.** FreeLLMAPI is guarded only by its dashboard login and the unified key, and a public route would hand out every provider key's quota.

## 4. Smoke Test

From any machine on the LAN:

```bash
curl -s -i http://<m1-lan-address>:3001/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"model": "custom:qwen2.5:7b", "temperature": 0, "stream": false,
       "messages": [{"role": "user", "content": "Reply with the JSON {\"ok\": true} and nothing else."}]}' \
  | grep -iE '^x-routed-via|"content"'
```

`X-Routed-Via` should name the custom Ollama provider, and the content should be the JSON. Run it twice: the second answer comes back noticeably faster, because the model was already loaded and stays loaded.

Swap `"model"` for a cloud id from `/v1/models` to check that the same endpoint reaches cloud engines too. Switching a consumer between local and cloud is then only a change to its model setting.
