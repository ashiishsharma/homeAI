"""API entrypoint. This is the only thing the Cloudflare tunnel exposes.

It never talks to the LLM: it verifies the request, puts the transcript on the
queue, and waits a bounded moment for the worker's answer.

Requests pass two independent checks, cheapest first:

1. the shared secret in the URL path, if one is configured, and
2. Amazon's request signature and timestamp.

The order matters. Signature verification fetches a certificate chain and
does an RSA verify, so it is expensive enough to be worth protecting; the
token check costs a constant-time string compare.
"""

import logging
import secrets
import time
from contextlib import asynccontextmanager

from ask_sdk_webservice_support.verifier import VerificationException
from ask_sdk_webservice_support.webservice_handler import WebserviceSkillHandler
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .agent import trim_history
from .config import get_settings
from .jobs import JobStore
from .skill import build_skill

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger(__name__)

settings = get_settings()
store = JobStore(settings)
skill = build_skill(settings, store)

# Signature and timestamp verification are what make it safe to expose this
# endpoint publicly. Requests not signed by Amazon are rejected before
# anything is queued.
webservice_handler = WebserviceSkillHandler(
    skill=skill,
    verify_signature=settings.verify_requests,
    verify_timestamp=settings.verify_requests,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not settings.skill_id:
        log.warning("SKILL_ID is unset: the skill will accept envelopes from any application")
    if not settings.endpoint_token:
        log.warning("ENDPOINT_TOKEN is unset: the skill endpoint is reachable at a guessable path")
    yield


app = FastAPI(title="advanced-home-ai", lifespan=lifespan)


def _not_found() -> Response:
    """Deny without confirming that anything lives here.

    A 401 would tell a scanner it had found the right path and only needed
    the credential; an indistinguishable 404 does not.
    """
    return JSONResponse({"detail": "not found"}, status_code=404)


def _token_accepted(candidate: str) -> bool:
    expected = settings.endpoint_token
    if not expected:
        return True
    # Constant-time, so a wrong token cannot be narrowed down by timing.
    return secrets.compare_digest(candidate, expected)


@app.get("/health")
def health() -> JSONResponse:
    redis_up = store.ping()
    body = {"status": "ok" if redis_up else "degraded", "redis": redis_up}
    return JSONResponse(body, status_code=200 if redis_up else 503)


async def _dispatch(request: Request) -> Response:
    # Verification signs the exact bytes received, so the raw body is required.
    body = (await request.body()).decode("utf-8")
    try:
        envelope = await run_in_threadpool(
            webservice_handler.verify_request_and_dispatch,
            http_request_headers=dict(request.headers),
            http_request_body=body,
        )
    except VerificationException:
        log.warning("rejected unverified request from %s", request.client)
        return JSONResponse({"detail": "invalid request signature"}, status_code=400)
    return JSONResponse(envelope)


@app.post("/alexa")
async def alexa(request: Request) -> Response:
    if settings.endpoint_token:
        # A token is required, so the bare path must not be a way around it.
        log.warning("rejected request to untokenised path from %s", request.client)
        return _not_found()
    return await _dispatch(request)


@app.post("/alexa/{token}")
async def alexa_with_token(token: str, request: Request) -> Response:
    if not _token_accepted(token):
        # Never log the supplied value: it would put guesses, and eventually
        # the real token, into the log file.
        log.warning("rejected request with bad endpoint token from %s", request.client)
        return _not_found()
    return await _dispatch(request)


# --- plain HTTP API, for callers on the LAN ------------------------------
#
# Same queue and same worker as the Alexa path, minus the Alexa parts: no
# signature (a LAN caller cannot produce one), no chunking (nothing here has
# an 8000-character speech limit), and no short wait budget.


class ChatRequest(BaseModel):
    utterance: str = Field(min_length=1)
    # Optional conversation key. Reusing one across calls gives the caller
    # multi-turn context, the same way an Alexa session does.
    session: str | None = None


async def _chat(payload: ChatRequest) -> Response:
    started = time.monotonic()

    history = (
        await run_in_threadpool(store.load_history, payload.session) if payload.session else []
    )
    job_id = await run_in_threadpool(store.submit, payload.utterance, history)
    answer = await run_in_threadpool(store.collect, job_id, settings.lan_wait_s)

    if answer is None:
        log.warning("chat job %s did not finish within %.0fs", job_id, settings.lan_wait_s)
        return JSONResponse(
            {"detail": "timed out waiting for the model", "job_id": job_id},
            status_code=504,
        )

    if payload.session:
        updated = trim_history(
            history
            + [
                {"role": "user", "content": payload.utterance},
                {"role": "assistant", "content": answer},
            ],
            settings.history_turns,
        )
        await run_in_threadpool(store.save_history, payload.session, updated)

    return JSONResponse({"answer": answer, "seconds": round(time.monotonic() - started, 2)})


@app.post("/chat")
async def chat(payload: ChatRequest) -> Response:
    if settings.endpoint_token:
        return _not_found()
    return await _chat(payload)


@app.post("/chat/{token}")
async def chat_with_token(token: str, payload: ChatRequest) -> Response:
    if not _token_accepted(token):
        log.warning("rejected chat request with bad endpoint token")
        return _not_found()
    return await _chat(payload)
