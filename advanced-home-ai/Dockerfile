FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

RUN useradd --create-home --uid 1000 app
USER app

# Overridden per service in compose: api runs uvicorn, worker runs the loop.
CMD ["python", "-m", "advanced_home_ai.worker"]
