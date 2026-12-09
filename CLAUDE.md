# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Layout

`homeAI` is a multi-project repository for self-hosted AI running on the home network. Each subdirectory is an independent project with its own toolchain; there is no shared build at this level, and nothing at the root is meant to be imported by a subproject.

| Path | What it is |
|---|---|
| `llm/` | Alexa voice agent backed by a local Ollama model. **Read `llm/CLAUDE.md` before touching anything in there** — it documents an asynchronous queue design and several VRAM and Alexa constraints that are not obvious from the code. |

Licensed GPL-3.0.

## Two Machines

This checkout lives on a **macOS** workstation. The systems it builds run on a **separate Linux box**, `developer-HP-ZBook-15-G5` — a Quadro P2000 with about 3.3 GB of usable VRAM, which is the binding constraint on model choice for anything here. Nothing run on the Mac exercises the GPU path.

macOS `python3` is 3.8 and too old for these projects; use `python3.11`.

## Working in a Subproject

Commands are project-scoped, not repo-scoped — run them from the subproject directory, not here. Each subproject's `CLAUDE.md` carries its own.

A subproject `.venv` is not relocatable: its scripts hard-code an absolute interpreter path, so moving a project directory breaks it. Recreate rather than repair:

```bash
rm -rf .venv && python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

## Repository State

`llm/` is tracked in full — source, tests, compose, deploy assets and docs. Two categories are deliberately absent and must stay that way:

- **`llm/.env`**, which holds the real `SKILL_ID` and `ENDPOINT_TOKEN`. Gitignored; it exists only on the ZBook. `llm/.env.example` is the committed template and carries placeholders only.
- **`.venv/`, `.idea/` and the various caches.** The root `.gitignore` covers only `.idea/` and `.DS_Store`; `.venv/`, `__pycache__/`, `*.egg-info/` and the pytest/ruff caches are ignored by `llm/.gitignore` alone. A new subproject needs its own `.gitignore` (or those patterns moved to the root) before its first `git add`.

The remote is `github.com/ashiishsharma/homeAI`, and it is **public** — anything committed here is world-readable, so keep real hostnames, tokens and skill IDs out of tracked files.
