"""Turning raw model output into something an Echo can read aloud."""

import re

_WHITESPACE = re.compile(r"\s+")
_MARKDOWN = re.compile(r"[*_`#>]+")
_URL = re.compile(r"https?://\S+")
_SENTENCE_END = re.compile(r"[.!?]")
# Small models sometimes narrate their reasoning before answering.
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
# Split points that keep a chunk boundary at the end of a spoken sentence.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

FALLBACK = "Sorry, I couldn't come up with an answer for that."
# Said when the LLM service itself failed: a rejected key, every free quota
# exhausted, or FreeLLMAPI unreachable. Distinct from FALLBACK, which would
# wrongly suggest the question was the problem.
UNAVAILABLE = "The AI service isn't available right now. Please try again in a little while."


def to_speech(text: str, truncated: bool) -> str:
    """Clean model output for speech synthesis.

    ``truncated`` is set when the answer was cut short: by the worker's
    runaway backstop, the provider's output cap, or a stream that ended
    without its [DONE] marker. In normal operation answers are complete and
    nothing is dropped here.
    """
    text = _THINK_BLOCK.sub(" ", text)
    text = _URL.sub(" ", text)
    text = _MARKDOWN.sub("", text)
    # Alexa rejects the whole response on a stray '&' in plain text output.
    # Done before collapsing whitespace so the padding here doesn't survive.
    text = text.replace("&", " and ")
    text = _WHITESPACE.sub(" ", text).strip()

    if truncated:
        text = _trim_to_last_sentence(text)

    return text or FALLBACK


def _trim_to_last_sentence(text: str) -> str:
    ends = [m.end() for m in _SENTENCE_END.finditer(text)]
    if not ends:
        return text
    return text[: ends[-1]].strip()


def split_for_speech(text: str, limit: int) -> list[str]:
    """Break an answer into pieces Alexa will accept, without losing any of it.

    Alexa refuses a response whose speech exceeds 8000 characters, so a long
    answer is delivered across several turns rather than being cut off.
    Splits on sentence boundaries; a single sentence longer than the limit is
    split on whitespace as a last resort.
    """
    text = text.strip()
    if not text:
        return [FALLBACK]
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current = ""
    for sentence in _SENTENCE_SPLIT.split(text):
        for piece in _hard_split(sentence, limit):
            if not current:
                current = piece
            elif len(current) + 1 + len(piece) <= limit:
                current = f"{current} {piece}"
            else:
                chunks.append(current)
                current = piece
    if current:
        chunks.append(current)
    return chunks


def _hard_split(sentence: str, limit: int) -> list[str]:
    if len(sentence) <= limit:
        return [sentence]

    pieces: list[str] = []
    current = ""
    for word in sentence.split(" "):
        if not current:
            current = word
        elif len(current) + 1 + len(word) <= limit:
            current = f"{current} {word}"
        else:
            pieces.append(current)
            current = word
    if current:
        pieces.append(current)
    return pieces
