"""API entrypoint. ``/alexa/{token}`` is the only thing the tunnel exposes.

It never talks to the model: every sentence but a control word goes on the
queue for the worker, and its reading is acted on here against Homebox.

Alexa requests pass two independent checks, cheapest first:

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
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ValidationError

from .config import get_settings
from .homebox import HomeboxClient, HomeboxUnavailable
from .jobs import JobStore
from .matching import place_names_for_model
from .skill import build_skill

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger(__name__)

settings = get_settings()
store = JobStore(settings)
hb = HomeboxClient(settings)
skill = build_skill(settings, store, hb)

# Signature and timestamp verification are what make it safe to expose this
# endpoint publicly. Requests not signed by Amazon are rejected before
# anything is queued or written.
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
    if not settings.homebox_api_key:
        log.warning("HOMEBOX_API_KEY is unset: every Homebox call will be refused")
    yield


app = FastAPI(title="homebox-alexa", lifespan=lifespan)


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


# --- the /parse test door, for callers on the LAN ---------------------------
#
# The same queue and worker as the Alexa path, so engines can be compared
# with curl: change LLM_MODEL, restart the worker, send the same sentence.
# It returns the reading the model made of it (``wording.py`` runs a set of
# sentences through it). Token only (a LAN caller cannot produce an Amazon
# signature), a long wait, and it never writes to Homebox.


class ParseRequest(BaseModel):
    utterance: str = Field(min_length=1)
    # What the assistant last asked, as a turn would send it ("Where are you
    # keeping the milk?"). Empty means nothing was asked.
    asked: str = ""


_RESULT_KEYS = ("ok", "reading", "routed_via", "reason", "model_seconds")


def _household_names() -> tuple[list[str], list[str]]:
    """The place and item names the model is told, as a turn sends them."""
    try:
        places = place_names_for_model(hb.places())
        items = sorted({item.name for item in hb.items()})
    except HomeboxUnavailable:
        # The model can still read the sentence; it just can't map names.
        log.warning("Homebox unreachable; parsing without place or item names")
        return [], []
    return places, items


async def _parse(payload: ParseRequest) -> Response:
    started = time.monotonic()
    places, items = await run_in_threadpool(_household_names)
    job_id = await run_in_threadpool(store.submit, payload.utterance, payload.asked, places, items)
    result = await run_in_threadpool(store.collect, job_id, settings.lan_wait_s)

    if result is None:
        log.warning("parse job %s did not finish within %.0fs", job_id, settings.lan_wait_s)
        return JSONResponse({"detail": "timed out waiting for the model"}, status_code=504)

    body = {key: result.get(key) for key in _RESULT_KEYS}
    body["seconds"] = round(time.monotonic() - started, 2)
    return JSONResponse(body)


async def _read_parse_request(request: Request) -> ParseRequest:
    """The body, read only once the token has been accepted.

    Declaring the body as a parameter would make FastAPI validate it before
    the route runs, so a wrong token with a bad body got a 422 naming the
    fields, which confirms the door exists. Read here, it can't.
    """
    try:
        return ParseRequest.model_validate_json(await request.body())
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False)) from None


@app.post("/parse")
async def parse(request: Request) -> Response:
    if settings.endpoint_token:
        return _not_found()
    return await _parse(await _read_parse_request(request))


@app.post("/parse/{token}")
async def parse_with_token(token: str, request: Request) -> Response:
    if not _token_accepted(token):
        log.warning("rejected parse request with bad endpoint token")
        return _not_found()
    return await _parse(await _read_parse_request(request))
