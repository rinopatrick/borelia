FROM python:3.11-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Apply Debian 13 security updates and verify the published minimum fixed versions
# (DSA-6693-1, DSA-6714-1). Accept newer updates without pinning to old packages.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends libc-bin login.defs \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc-bin)" ge '2.41-12+deb13u6' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' login.defs)" ge '1:4.17.5-0+deb13u1' \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 10001 borelia \
    && mkdir -p /app/backend/data \
    && chown -R borelia:borelia /app

# Install pinned Python dependencies, then strip build/packaging tooling from runtime image
COPY --chown=borelia:borelia backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt \
    && python -m pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.11/ensurepip/_bundled \
              /usr/local/lib/python3.11/site-packages/pip* \
              /usr/local/lib/python3.11/site-packages/setuptools* \
              /usr/local/lib/python3.11/site-packages/wheel*

# Copy application files (alembic.ini required at startup for migration verification)
COPY --chown=borelia:borelia backend/ ./backend/
COPY --chown=borelia:borelia frontend/ ./frontend/
COPY --chown=borelia:borelia run.py ./run.py
COPY --chown=borelia:borelia requirements.txt ./requirements.txt
COPY --chown=borelia:borelia alembic.ini ./alembic.ini

USER borelia

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2).status < 500 else 1)"

# Schema migrations are a deploy step, not a worker startup step. Set
# BORELIA_ENV=prod and run `alembic upgrade head` once before starting workers.
ENV BORELIA_ENV=prod
CMD ["sh", "-c", "exec python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --workers ${BORELIA_WORKERS:-2} --proxy-headers --forwarded-allow-ips \"${BORELIA_FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}\""]
