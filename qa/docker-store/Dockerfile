FROM python:3.12-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium curl gnupg gpg-agent jq zip socat nodejs \
    && ln -s /usr/bin/chromium /usr/local/bin/google-chrome \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-local.txt requirements-web.txt /tmp/qa-requirements/
RUN python -m pip install --no-cache-dir -r /tmp/qa-requirements/requirements-web.txt aiohttp requests duckduckgo-search

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/src:/src/tests
WORKDIR /src
