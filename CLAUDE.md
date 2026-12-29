# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Layout

`homeAI` is a multi-project repository for AI services and home automation run on the home network. Each subdirectory is an independent project with its own toolchain; there is no shared build at this level, nothing at the root is meant to be imported by a subproject, and **no subproject imports, links to or shares runtime resources with another**.

| Path | What it is |
|---|---|
| `llm/` | Alexa voice agent ("home ai") backed by a local Ollama model. **Read `llm/CLAUDE.md` before touching anything in there** — it documents an asynchronous queue design and several VRAM and Alexa constraints that are not obvious from the code. |
| `advanced-home-ai/` | A second, separate Alexa voice agent ("advanced home ai") answering through cloud models via FreeLLMAPI. It began as a copy of `llm/` and shares nothing with it. **Read `advanced-home-ai/CLAUDE.md` before touching it.** |
| `freellmapi/` | A standalone FreeLLMAPI stack: one OpenAI-compatible endpoint over the free tiers of many cloud LLM providers. Tied to no consumer; `advanced-home-ai/` is one. |
| `homebox-alexa/` | A third, separate Alexa skill ("home box"): a voice-run household inventory stored in Homebox. Everything said to it, except a few control words, is read by a model reached through the M1 Pro's FreeLLMAPI; the inventory rules themselves are code. **Read `homebox-alexa/CLAUDE.md` before touching it.** |
| `homebox/` | A standalone [Homebox](https://github.com/sysadminsmedia/homebox) stack, the inventory `homebox-alexa/` reads and writes. It holds the only data here that can't be rebuilt, so its README covers nightly backups and a tested restore. |
| `mac-llm/` | A runbook with no code: the M1 Pro as a model server, with native Ollama and its own FreeLLMAPI. Tied to no consumer; `homebox-alexa/` is one. |
| `openhab-alexa/` | A fourth, separate Alexa skill ("home switch"): turns openHAB switches on and off and says whether one is on, calling openHAB's REST API directly on the GL752VW, with no cloud in the path. No model. **Read `openhab-alexa/CLAUDE.md` before touching it.** |
| `openHAB/` | Setup notes and REST scripts for the GL752VW's openHAB (sitemap, Main UI pages, rules), such as the water-tank levels. Not an AI service; shares nothing with the other subprojects. Its scripts read `OPENHAB_URL` and `OPENHAB_TOKEN` from the environment or `~/.zshrc`; **read `openHAB/README.md` first**. |

`llm/`, `advanced-home-ai/`, `homebox-alexa/` and `openhab-alexa/` run **side by side, permanently**, as four skills on the same Echo Dot. None replaces another; don't remove or rewire one while working on another.

Licensed GPL-3.0.

## Four Machines

Real hostnames, addresses and tunnel names for the machines other than the ZBook are kept out of this repo.

- **The dev Mac**: this checkout lives on this **macOS** workstation. Nothing run on it exercises a GPU path.
- **The ZBook**, `developer-HP-ZBook-15-G5` (Linux), runs `llm/`, `advanced-home-ai/` and its own `freellmapi/`. Its Quadro P2000, with about 3.3 GB of usable VRAM, is the binding constraint on model choice for `llm/`.
- **The GL752VW** (Ubuntu) runs `homebox/`, `homebox-alexa/` and `openhab-alexa/`. They sit beside openHAB, MediaCMS and that machine's own cloudflared tunnel, and share nothing with them, except that `openhab-alexa/` calls openHAB's REST API.
- **The M1 Pro** (macOS) runs its own FreeLLMAPI, used only by Home Box AI integration, plus Ollama natively, serving Home Box AI integration's default model on the LAN (`mac-llm/`).

Home Box AI integration never uses anything on the ZBook, and the two ZBook skills never use the M1 Pro.

macOS `python3` is 3.8 and too old for these projects. Homebrew's `python@3.11` is no longer installed on this Mac — only `python3.14` and `python3.15` are — so local venvs are built with `python3.14`. A venv created from the old 3.11 (such as `llm/.venv`) no longer works and has to be recreated. `brew install python@3.11` would bring back an exact match for the containers, which pin their own Python (3.11).

## Working in a Subproject

Commands are project-scoped, not repo-scoped — run them from the subproject directory, not here. Each subproject's `CLAUDE.md` carries its own.

A subproject `.venv` is not relocatable: its scripts hard-code an absolute interpreter path, so moving a project directory breaks it. Recreate rather than repair:

```bash
rm -rf .venv && python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

## Repository State

Every subproject is tracked in full — source, tests, compose, deploy assets and docs. Two categories are deliberately absent and must stay that way:

- **Each subproject's `.env`**: the real `SKILL_ID`, `ENDPOINT_TOKEN` and `LLM_API_KEY` for the Alexa agents, Home Box AI integration's `HOMEBOX_API_KEY`, Home Switch's `OPENHAB_TOKEN`, Homebox's `HBOX_AUTH_API_KEY_PEPPER`, and FreeLLMAPI's `ENCRYPTION_KEY`. Each is gitignored by its own subproject's `.gitignore` and exists only on the machine that runs that subproject; the committed `.env.example` files carry placeholders only.
- **`.venv/`, `.idea/` and the various caches.** The root `.gitignore` covers only `.idea/` and `.DS_Store`; `.venv/`, `__pycache__/`, `*.egg-info/` and the pytest/ruff caches are ignored only by each Python subproject's own `.gitignore` (`llm/`, `advanced-home-ai/`, `homebox-alexa/`, `openhab-alexa/`). `homebox/` and `mac-llm/` have their own `.gitignore` for `.env`. A new subproject needs its own `.gitignore` (or those patterns moved to the root) before its first `git add`.

The remote is `github.com/ashiishsharma/homeAI`, and it is **public** — anything committed here is world-readable, so keep real hostnames, tokens and skill IDs out of tracked files.
