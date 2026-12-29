FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

RUN useradd --create-home --uid 1000 app
USER app

# --no-access-log is required, not cosmetic: the endpoint token rides in the
# URL path, and uvicorn's access log would write it to disk on every request.
CMD ["uvicorn", "openhab_alexa.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log"]
