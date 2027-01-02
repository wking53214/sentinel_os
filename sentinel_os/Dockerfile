FROM python:3.11-slim

WORKDIR /app

# curl is needed by the healthcheck below (docker-compose-prod.yml also
# curls /health directly), and it isn't in python:3.11-slim by default.
# git is needed by pip: requirements.txt installs Conservation_Kernel, CNS
# and DIT from GitHub by commit or tag, and python:3.11-slim has no git, so
# the requirements step below failed without it.
RUN apt-get update && apt-get install -y --no-install-recommends curl git \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies from requirements.txt. Previously this only
# installed numpy+pytest and skipped requirements.txt entirely -- the
# built image was missing fastapi, anthropic, psycopg2-binary, pydantic,
# uvicorn, and python-dotenv, so it would fail on import as soon as it
# started. requirements.txt already includes numpy and pytest.
COPY requirements.txt requirements-connections.txt /app/
# The second line installs the optional connections (docs/CONNECTIONS.md), each off until configured.
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --no-deps -r requirements-connections.txt

# Copy code
COPY . /app

# Set production environment. FORTRESS_ENV=production is the repo's one
# production switch (api_key_auth, the ledger and sage_k read it). This line
# used to set ICEBERG_ENV, a name no code reads, so a bare `docker run` of
# this image started with no API-key guard and printed a development key.
ENV PYTHONUNBUFFERED=1
ENV FORTRESS_ENV=production

# Run as a non-root user. The head anchor's directory is made here because
# Docker gives a new named volume the ownership of the directory it covers:
# without it docker-compose.yml's ledger_anchor volume belongs to root, and the
# worker refuses to start on an anchor it cannot write.
#
# Three accounts, because SIGNET decides by account number who may ask for
# which signature: iceberg runs the worker, signet (1001) holds the keys, and
# operator (1002) is for the commands that record what a named person did. The
# last shares iceberg's group, and the anchor's directory is open to that
# group, because both seal the anchor. SIGNET's directories are its own.
# The code belongs to root, and every account only reads it: a worker that was
# taken over must not rewrite a command that a person, or a check, runs next.
RUN useradd --create-home --uid 1000 iceberg \
    && useradd --create-home --uid 1001 signet \
    && useradd --create-home --uid 1002 --gid iceberg operator \
    && mkdir -p /var/lib/sentinel/anchor \
    && chown iceberg:iceberg /var/lib/sentinel/anchor \
    && chmod -R a+rX,go-w /app \
    && chmod 0770 /var/lib/sentinel/anchor \
    && install -d -o signet -g signet -m 0700 /var/lib/signet /var/lib/signet-root \
    && install -d -o signet -g signet -m 0755 /var/lib/signet-public /run/signet
USER iceberg

# Port follows the default CMD (see the end of this file): the image's
# default program is api_server_v2.py, the governed ingress, which
# listens on INGRESS_PORT (default 8000). The IVR lane
# (api_server_resilient.py, port 9090) moved to the GSA-815 repo.
EXPOSE 8000

# Health check: previously this always exited 0 regardless of whether the
# app was actually up (`python3 -c "import sys; sys.exit(0)"`), which is a
# no-op that never reports unhealthy. Curl the real health endpoint the
# resilient API server exposes instead. If your entrypoint doesn't serve
# /health (e.g. a non-API worker process), override HEALTHCHECK for that
# image/service.
#
# Protocol fallback (2026-08-07): api_server_resilient.py serves HTTPS
# (self-signed cert) whenever ./certs/cert.pem + key.pem exist at
# startup, plain HTTP otherwise -- and cert presence depends on the
# build context, not anything this Dockerfile pins. A plain `curl
# http://` healthcheck against a TLS-serving instance gets "Empty reply
# from server" at the TLS handshake, never reaching the app -- confirmed
# live against a 2-day-old container stuck reporting unhealthy on every
# check despite the app itself answering /health fine over HTTPS. Try
# HTTPS (-k: the cert is self-signed, curl has no CA to validate it
# against) first, fall back to HTTP -- correct whichever mode the app
# actually started in, instead of assuming one.
#
# Port follows the default CMD as of the governed-lane wiring: probing
# 9090 while the default program serves 8000 would report unhealthy
# forever against a perfectly working app -- the exact failure the
# protocol fallback above was added to fix, in a different disguise.
# Every docker-compose.yml service declares its own healthcheck, so this
# line only governs a bare `docker run`.
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
  CMD curl -fsk https://localhost:${INGRESS_PORT:-8000}/health || curl -fs http://localhost:${INGRESS_PORT:-8000}/health || exit 1

# Run the governed ingress. The image's default program is what a bare
# `docker run` starts, and that is the governed lane: ingress -> redis
# queue -> sentinel_worker -> GovernanceHarness (+ Reg B lens). The IVR
# lane (api_server_resilient.py -> resilient_harness ->
# IcebergProductionHarness, port 9090) moved to the GSA-815 repo along
# with the rest of the telephony application; docker-compose-prod.yml and
# k8s/ moved with it.
CMD ["python3", "api_server_v2.py"]
