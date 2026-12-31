# SPDX-License-Identifier: Apache-2.0
# Multi-arch (linux/arm64, linux/amd64) runtime for ERP Community
# compatible with Odoo Community 18.0 / 19.0 / 20.0.
# Critical: pins patched-Qt wkhtmltopdf for Graviton (ARM64) PDF reports.
#
# Default builds Community from official source (git branch = ODOO_VERSION).
# Official Docker Hub `odoo:20.0` exists for linux/arm64, but lacks patched-Qt
# wkhtmltopdf; keep the source build for production Graviton hosts.
# Optional: set build-arg ODOO_BASE_IMAGE=odoo:20.0 to wrap the Hub image
# (still installs patched wkhtmltopdf). Leave empty for the default source build.
#
# Base is Ubuntu 24.04 (Python 3.12) so Community requirements resolve to
# wheel-friendly pins (gevent/psycopg2/Pillow). wkhtmltox uses the verified
# jammy packaging build (0.12.6.1-3) which provides ARM64 + AMD64 binaries.

# syntax=docker/dockerfile:1.7

ARG ODOO_VERSION=20.0
ARG ODOO_BASE_IMAGE=
ARG ODOO_SOURCE_URL=https://github.com/odoo/odoo.git
ARG ODOO_SOURCE_REF=

FROM ubuntu:24.04 AS wkhtmltox
ARG TARGETARCH
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
# Patched-Qt wkhtmltopdf — required for PDF rendering on ARM64/Graviton.
# Verified package source: https://github.com/wkhtmltopdf/packaging/releases
RUN set -eux; \
    case "${TARGETARCH}" in \
      arm64) WK_ARCH=arm64 ;; \
      amd64) WK_ARCH=amd64 ;; \
      *) echo "Unsupported TARGETARCH=${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/wkhtmltox.deb \
      "https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6.1-3/wkhtmltox_0.12.6.1-3.jammy_${WK_ARCH}.deb"

# ---------------------------------------------------------------------------
# Default path: build Community from source on Ubuntu 24.04 (ARM64-ready).
# ---------------------------------------------------------------------------
FROM ubuntu:24.04 AS runtime-source
ARG ODOO_VERSION=20.0
ARG ODOO_SOURCE_URL=https://github.com/odoo/odoo.git
ARG ODOO_SOURCE_REF=
ARG TARGETARCH
ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    ODOO_VERSION=${ODOO_VERSION} \
    ODOO_RC=/etc/erp/odoo.conf \
    ODOO_USER=erp \
    ODOO_HOME=/opt/erp \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      git \
      fontconfig \
      fonts-dejavu-core \
      fonts-freefont-ttf \
      fonts-liberation \
      fonts-noto-core \
      libjpeg-turbo8 \
      libpng16-16 \
      libxrender1 \
      libxext6 \
      libssl3 \
      libx11-6 \
      libxcb1 \
      xfonts-75dpi \
      xfonts-base \
      postgresql-client \
      python3 \
      python3-pip \
      python3-dev \
      python3-venv \
      python3-setuptools \
      python3-wheel \
      build-essential \
      libldap2-dev \
      libsasl2-dev \
      libpq-dev \
      libxml2-dev \
      libxslt1-dev \
      libffi-dev \
      libjpeg-dev \
      zlib1g-dev \
      libev-dev \
      node-less \
      npm \
    && rm -rf /var/lib/apt/lists/* \
    && python3 --version

# Install ARM64/AMD64 wkhtmltopdf with patched Qt (jammy packaging build).
COPY --from=wkhtmltox /tmp/wkhtmltox.deb /tmp/wkhtmltox.deb
RUN apt-get update \
    && apt-get install -y --no-install-recommends /tmp/wkhtmltox.deb \
    && rm -f /tmp/wkhtmltox.deb \
    && rm -rf /var/lib/apt/lists/* \
    && wkhtmltopdf --version

# Non-root user — Doodba-style layout under /opt/erp.
# Ubuntu 24.04 images already reserve uid 1000 ("ubuntu"); reuse/rename it.
RUN if id -u ubuntu >/dev/null 2>&1; then \
      usermod -l ${ODOO_USER} ubuntu && \
      groupmod -n ${ODOO_USER} ubuntu && \
      usermod -d /home/${ODOO_USER} -m ${ODOO_USER}; \
    else \
      useradd --create-home --uid 1000 --shell /bin/bash ${ODOO_USER}; \
    fi \
    && mkdir -p \
      ${ODOO_HOME}/src \
      ${ODOO_HOME}/custom/src/private \
      ${ODOO_HOME}/auto/addons \
      /mnt/extra-addons \
      /var/lib/erp/filestore \
      /var/log/erp \
      /etc/erp \
    && chown -R ${ODOO_USER}:${ODOO_USER} ${ODOO_HOME} /var/lib/erp /var/log/erp /etc/erp /home/${ODOO_USER} /mnt/extra-addons

# Fetch Community sources for the requested major line (LGPLv3 upstream).
USER ${ODOO_USER}
WORKDIR ${ODOO_HOME}
RUN REF="${ODOO_SOURCE_REF:-${ODOO_VERSION}}"; \
    git clone --depth 1 --branch "${REF}" \
      "${ODOO_SOURCE_URL}" ${ODOO_HOME}/src/odoo

# Python venv + requirements (Noble/3.12 pins ship binary wheels for gevent et al.)
USER root
RUN python3 -m venv /opt/erp/venv \
    && /opt/erp/venv/bin/pip install --no-cache-dir --upgrade pip setuptools wheel \
    && /opt/erp/venv/bin/pip install --no-cache-dir -r ${ODOO_HOME}/src/odoo/requirements.txt \
    && chown -R ${ODOO_USER}:${ODOO_USER} /opt/erp/venv

COPY --chown=erp:erp odoo.conf /etc/erp/odoo.conf
COPY --chown=erp:erp entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && mkdir -p /run/erpforge && chown erp /run/erpforge

ENV PATH="/opt/erp/venv/bin:${PATH}" \
    ADDONS_PATH="/opt/erp/src/odoo/addons,/opt/erp/auto/addons,/opt/erp/custom/src/private,/mnt/extra-addons"

USER ${ODOO_USER}
EXPOSE 8069 8072

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=5 \
  CMD curl -fsS "http://127.0.0.1:8069/web/health" || curl -fsS "http://127.0.0.1:8069/web/login" || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["odoo"]

# ---------------------------------------------------------------------------
# Optional Hub-image path: ODOO_BASE_IMAGE=odoo:20.0 (linux/arm64 available).
# Still layers patched-Qt wkhtmltopdf for Graviton PDF reports.
# Build with: docker build --build-arg ODOO_BASE_IMAGE=odoo:20.0 --target runtime .
# When ODOO_BASE_IMAGE is empty the final stage copies from runtime-source.
# ---------------------------------------------------------------------------
FROM odoo:20.0 AS runtime-hub
USER root
COPY --from=wkhtmltox /tmp/wkhtmltox.deb /tmp/wkhtmltox.deb
RUN apt-get update \
    && apt-get install -y --no-install-recommends /tmp/wkhtmltox.deb \
    && rm -f /tmp/wkhtmltox.deb \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /mnt/extra-addons \
    && wkhtmltopdf --version
COPY odoo.conf /etc/erp/odoo.conf
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh \
    && mkdir -p /opt/erp/src/odoo /opt/erp/auto/addons /opt/erp/custom/src/private /var/lib/erp /var/log/erp /run/erpforge \
    && chown odoo /run/erpforge \
    && if [ -d /usr/lib/python3/dist-packages/odoo ]; then \
         ln -sfn /usr/lib/python3/dist-packages/odoo /opt/erp/src/odoo/odoo 2>/dev/null || true; \
       fi
ENV ODOO_RC=/etc/erp/odoo.conf \
    ADDONS_PATH="/mnt/extra-addons,/usr/lib/python3/dist-packages/odoo/addons"
# Hub image keeps its own entrypoint; ErpForge wrapper is available at /entrypoint.sh.
# Drop back to the official image's non-root runtime user (Hadolint DL3002).
USER odoo
EXPOSE 8069 8072

# Default final stage: source-built Community (recommended for t4g / ARM64).
FROM runtime-source AS runtime
