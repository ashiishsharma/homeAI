"""Progressive response directives: spoken filler while the worker thinks.

Alexa plays this immediately so the user isn't left in silence during the
few seconds a turn spends waiting on the queue. Strictly best-effort — it is
never allowed to add latency to, or fail, the turn it decorates.
"""

import logging
import threading

import httpx

log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(2.0, connect=1.0)


def send(handler_input, speech: str) -> None:
    """Fire a VoicePlayer.Speak directive in the background."""
    try:
        system = handler_input.request_envelope.context.system
        endpoint = system.api_endpoint
        token = system.api_access_token
        request_id = handler_input.request_envelope.request.request_id
    except AttributeError:
        log.debug("request carries no directive endpoint; skipping filler")
        return

    if not endpoint or not token:
        return

    payload = {
        "header": {"requestId": request_id},
        "directive": {"type": "VoicePlayer.Speak", "speech": speech},
    }

    def _post() -> None:
        try:
            httpx.post(
                f"{endpoint}/v1/directives",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
                timeout=_TIMEOUT,
            )
        except httpx.HTTPError:
            log.debug("progressive response failed", exc_info=True)

    threading.Thread(target=_post, daemon=True).start()
