"""API entrypoint. ``/alexa/{token}`` is the only thing the tunnel exposes.

Alexa requests pass two independent checks, cheapest first:

1. the shared secret in the URL path, if one is configured, and
2. Amazon's request signature and timestamp (and SKILL_ID, in the skill).

The order matters. Signature verification fetches a certificate chain and
does an RSA verify, so it is expensive enough to be worth protecting; the
token check costs a constant-time string compare. Nothing reaches openHAB
until both have passed.
"""

import logging
import secrets
from contextlib import asynccontextmanager

from ask_sdk_webservice_support.verifier import VerificationException
from ask_sdk_webservice_support.webservice_handler import WebserviceSkillHandler
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from .config import get_settings
from .openhab import OpenHABClient, OpenHABUnavailable
from .skill import build_skill

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger(__name__)

settings = get_settings()
oh = OpenHABClient(settings)
skill = build_skill(settings, oh)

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
    if not settings.openhab_token:
        log.warning("OPENHAB_TOKEN is unset: openHAB will likely refuse every call")
    yield


app = FastAPI(title="openhab-alexa", lifespan=lifespan)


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
    """Not routed through the tunnel: for the deploy runbook and the LAN."""
    try:
        count = len(oh.devices())
    except OpenHABUnavailable as exc:
        log.warning("health: openHAB unavailable: %s", exc)
        return JSONResponse({"status": "degraded", "openhab": False, "devices": 0}, status_code=503)
    return JSONResponse({"status": "ok", "openhab": True, "devices": count})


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
