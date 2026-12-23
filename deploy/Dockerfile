# Multi-target Dockerfile for Virtbyte. Build from the repository root:
#   docker build --network host -f deploy/Dockerfile -t virtbyte:local .
#   docker build --network host -f deploy/Dockerfile --target frontend-dev -t virtbyte-frontend:dev .
#   docker build --network host -f deploy/Dockerfile --target frontend-prod -t virtbyte-frontend:prod .

FROM node:22-alpine AS frontend-deps
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable && corepack prepare pnpm@10.33.0 --activate
WORKDIR /src/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

FROM frontend-deps AS frontend-dev
COPY frontend/ ./
ENV HOSTNAME=0.0.0.0 \
    PORT=3000 \
    NEXT_DEV=1 \
    VIRTBYTE_BACKEND_URL=http://127.0.0.1:8000
EXPOSE 3000
CMD ["sh", "-c", "CI=true pnpm install --frozen-lockfile --prefer-offline && exec pnpm dev"]

FROM frontend-deps AS frontend-build
COPY frontend/ ./
RUN pnpm build

FROM nginx:1.27-alpine AS frontend-prod
LABEL org.opencontainers.image.licenses="MIT"
COPY deploy/nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=frontend-build /src/frontend/out /usr/share/nginx/html
ENV VIRTBYTE_BACKEND_UPSTREAM=backend:8000
EXPOSE 80

FROM python:3.14-slim AS python-uv
RUN pip install --no-cache-dir uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY pyproject.toml uv.lock LICENSE ./
COPY packages packages

FROM python-uv AS build-backend
RUN uv sync --frozen --no-dev --package virtbyte-backend --no-editable

FROM python-uv AS build-agent
RUN uv sync --frozen --no-dev --package virtbyte-agent --no-editable

FROM python-uv AS build
RUN uv sync --frozen --no-dev --all-packages --no-editable

FROM python:3.14-slim AS backend-runtime
LABEL org.opencontainers.image.licenses="MIT"
COPY LICENSE /usr/share/licenses/virtbyte/LICENSE
# qemu-img and bubblewrap validate uploaded images in a sandbox, xorriso builds
# cloud-init media, and util-linux provides prlimit.
RUN apt-get update \
 && apt-get install -y --no-install-recommends qemu-utils bubblewrap xorriso util-linux \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home-dir /var/lib/virtbyte --create-home virtbyte \
 && install -d -m 0700 -o 10001 -g 10001 /var/lib/virtbyte/images
COPY --from=build-backend /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    VIRTBYTE_HTTP_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1
USER 10001
WORKDIR /var/lib/virtbyte
CMD ["virtbyte-backend", "serve"]

FROM python:3.14-slim AS agent-runtime
LABEL org.opencontainers.image.licenses="MIT"
COPY LICENSE /usr/share/licenses/virtbyte/LICENSE
# qemu-img validates pool images on-host, xorriso builds cloud-init media, and util-linux provides host runtime tools.
RUN apt-get update \
 && apt-get install -y --no-install-recommends qemu-utils xorriso util-linux \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10002 --home-dir /var/lib/virtbyte-agent --create-home virtbyte-agent
COPY --from=build-agent /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1
WORKDIR /var/lib/virtbyte-agent
CMD ["virtbyte-agent", "serve"]

FROM backend-runtime AS runtime
# All-in-one Python runtime kept for local Compose (deploy/compose.local.yaml).
COPY --from=build /opt/venv /opt/venv
COPY --from=frontend-build /src/frontend/out /opt/virtbyte/frontend
ENV VIRTBYTE_FRONTEND_DIR=/opt/virtbyte/frontend
