# syntax=docker/dockerfile:1.4
FROM python:3.11-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
# ALB → container HTTP: trust proxy headers so redirects and absolute URLs use the client TLS scheme (https).
ENV FORWARDED_TRUSTED_HOSTS=*

# System deps:
# - unixODBC + Microsoft ODBC Driver 18 for SQL Server (pyodbc).
# - libzbar0 for QR/barcode scan (pyzbar): sync aisle code scan API here, and Phase 3 CODE_SCAN
#   worker path in Dockerfile.worker (both images install libzbar0).
# - tesseract-ocr (+ spa/eng) for Phase 4 INTERNAL_OCR: OpenCloud DEV spawns on-demand workers
#   inside this API container (docker-compose only runs `api`), so the binary must live here too.
# - Use Microsoft's Debian 13 repository package, which configures APT for amd64 and arm64.
COPY docker/install_fixed_libexpat.sh /tmp/install_fixed_libexpat.sh
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    libglib2.0-0 \
    libgssapi-krb5-2 \
    libsm6 \
    libxext6 \
    libxrender1 \
    libxcb1 \
    libgl1 \
    libzbar0 \
    tesseract-ocr \
    tesseract-ocr-spa \
    tesseract-ocr-eng \
    unixodbc \
    && curl -fsSL https://packages.microsoft.com/config/debian/13/packages-microsoft-prod.deb \
        -o /tmp/packages-microsoft-prod.deb \
    && echo "d0c2f69250c6ce0d4c6220b142f999d039a3c560af7f980b943687d106ca8e38  /tmp/packages-microsoft-prod.deb" | sha256sum -c \
    && dpkg -i /tmp/packages-microsoft-prod.deb \
    && rm /tmp/packages-microsoft-prod.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 \
    && echo "msodbcsql18 image arch audit: $(dpkg --print-architecture)" \
    && dpkg -s msodbcsql18 | grep -E '^Package:|^Version:|^Architecture:' \
    && bash /tmp/install_fixed_libexpat.sh \
    && rm -f /tmp/install_fixed_libexpat.sh \
    && rm -rf /var/lib/apt/lists/*

# Non-root user (uid/gid 10001) before COPY so --chown works without recursive chown of the tree.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/output \
    && chown appuser:appuser /app /app/output

COPY requirements.txt .
COPY docker/verify_api_runtime_deps.py /tmp/verify_api_runtime_deps.py

# pip is used during the build only. Its wheel bundles its own copy of setuptools.
RUN pip install --no-cache-dir --upgrade pip "setuptools>=84.2.1" \
    && pip install --no-cache-dir -r requirements.txt \
    && python -m pip uninstall --yes pip \
    && python /tmp/verify_api_runtime_deps.py \
    && rm -f /tmp/verify_api_runtime_deps.py

COPY --chown=appuser:appuser . .
USER appuser

EXPOSE 8000

# Liveness against the existing public /health endpoint (curl already installed for ODBC setup).
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS --connect-timeout 3 --max-time 5 http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "src.api.server:app", "--host", "0.0.0.0", "--port", "8000"]
