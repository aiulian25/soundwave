# Build stage - only for compiling dependencies
FROM python:3.11-slim AS builder

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Upgrade setuptools and wheel to address CVEs in vendored copies bundled with setuptools:
# - CVE-2026-24049: wheel privilege escalation (fixed in wheel 0.46.2)
# - CVE-2026-23949: jaraco.context path traversal (fixed in setuptools >=80.0.0 vendored deps)
# Pinned (CNT-03); both are build-only and removed from the runtime image below.
RUN pip install --no-cache-dir --upgrade "setuptools==82.0.1" "wheel==0.47.0"

# Install Python dependencies globally from the lock: requirements.txt pins every package,
# indirect ones included, with hashes (generated from requirements.in), so the same commit
# always installs the same set. Do NOT install anything unpinned here (CNT-02).
COPY backend/requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
# What this build installed, kept in the image so it can be compared with the lock.
RUN pip freeze > /resolved-requirements.txt

# Frontend build stage — compile the React/TypeScript SPA from source so the image is
# self-contained and never ships a stale committed frontend/dist. Keep this version equal to
# frontend/.node-version, which CI reads; frontend/src/toolchain.test.ts fails if they differ.
FROM node:22.23.4-slim AS frontend
WORKDIR /fe
# Install deps first so this layer is cached unless the manifests change.
COPY frontend/package*.json frontend/.npmrc ./
RUN npm ci
# Build the SPA: `npm run build` == `tsc && vite build` -> /fe/dist
COPY frontend ./
COPY backend/config/version.py /backend/config/version.py
RUN npm run build

# JavaScript runtime for yt-dlp's YouTube challenge solver (yt-dlp-ejs). YouTube now makes
# the player solve an "n" challenge in JavaScript before it serves media; without a runtime
# yt-dlp fails with "n challenge solving failed". Deno is yt-dlp's recommended runtime: it
# runs the solver with no filesystem, network or environment permissions by default, which
# matters because the script it executes comes from YouTube. The `bin` image is the single
# binary; it is dynamically linked against glibc, so it runs on the Debian base below.
FROM denoland/deno:bin-2.9.10 AS deno

# Final stage - runtime only
FROM python:3.11-slim

# Create a non-root user and group with the IDs Compose runs the container as (`user: "1000:1000"`).
# Without a name for those IDs, Celery cannot look the group up and warns on every start.
ARG APP_UID=1000
ARG APP_GID=1000
RUN groupadd -r -g "$APP_GID" appgroup \
    && useradd --no-log-init -r -u "$APP_UID" -g appgroup -d /app -s /sbin/nologin -c "Docker image user" appuser

# Install only runtime dependencies (no build-essential).
# --no-install-recommends keeps the image minimal; apt-get upgrade applies the latest
# OS security patches.
# CNT-04: ffmpeg pulls the mesa/GL stack (libavdevice's OpenGL/KMS *output devices*),
# which audio-only conversion never uses and which carries unfixable CRITICALs
# (CVE-2026-40393). The mesa DRI/GLX/gallium drivers are dlopen'd only for actual GL
# rendering, so we force-remove them. NB: libgbm1 (libgbm.so.1) is DT_NEEDED by
# libavdevice — removing it breaks the ffmpeg binary — so it is intentionally kept.
# The runtime never runs apt again, so the residual dep state is inert.
# F16: libsndfile1 is the soundfile backend librosa uses to decode audio for feature
# extraction. Note: the librosa stack in requirements.txt (numpy/scipy/numba/llvmlite)
# adds roughly a few hundred MB to the image — accepted for the sonic-similarity feature.
#
# CI passes a value unique to each run, so this layer — and only this layer onward —
# always re-runs and picks up the current OS security patches. Without it the build
# cache replayed a stale `apt-get upgrade`, shipping known-vulnerable openssl/pcre2 in
# :main between weekly rebuilds. The expensive builder/frontend stages stay cached.
# Unset locally, so local builds cache as before.
ARG OS_PATCH_CACHE_BUST
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends curl ffmpeg libsndfile1 \
    && for pkg in libgl1-mesa-dri libglx-mesa0 mesa-libgallium; do \
         dpkg --purge --force-depends "$pkg" 2>/dev/null || true; \
       done \
    && rm -rf /var/lib/apt/lists/*

# Copy Python packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY --from=deno /deno /usr/local/bin/deno
# Never phone home for Deno release checks, and never block on a permission prompt — the
# solver runs unattended inside download jobs.
ENV DENO_NO_UPDATE_CHECK=1 \
    DENO_NO_PROMPT=1
# librosa's compiled-code cache: Numba refuses to run at all when it cannot write one, and the
# production container's filesystem is read-only apart from /tmp.
ENV NUMBA_CACHE_DIR=/tmp/numba

# Remove build tools not needed at runtime — eliminates pip/setuptools/wheel CVEs
# and reduces image size. The app is a Django server; it never installs packages at runtime.
RUN rm -rf \
    /usr/local/lib/python3.11/site-packages/pip \
    /usr/local/lib/python3.11/site-packages/pip-*.dist-info \
    /usr/local/lib/python3.11/site-packages/setuptools \
    /usr/local/lib/python3.11/site-packages/setuptools-*.dist-info \
    /usr/local/lib/python3.11/site-packages/wheel \
    /usr/local/lib/python3.11/site-packages/wheel-*.dist-info \
    /usr/local/bin/pip \
    /usr/local/bin/pip3 \
    /usr/local/bin/pip3.11 \
    /usr/local/bin/wheel

WORKDIR /app

# Copy backend code
COPY backend /app/backend
# Copy frontend build from the frontend stage (always fresh from source, never a stale
# committed copy).
COPY --from=frontend /fe/dist /app/frontend/dist
# Copy assets
COPY docker_assets /app/docker_assets
COPY --from=builder /resolved-requirements.txt /app/resolved-requirements.txt

# Set ownership for the app directory
RUN chown -R appuser:appgroup /app && chmod -R 755 /app

WORKDIR /app/backend

# Make startup script executable
RUN chmod +x /app/docker_assets/run.sh

# Switch to the non-root user
USER appuser

EXPOSE 8888

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -sf http://localhost:8888/api/ping/ || exit 1

CMD ["/app/docker_assets/run.sh"]
