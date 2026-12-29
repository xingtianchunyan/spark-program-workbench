FROM caddy:2.11.9-alpine AS proxy

FROM node:24-bookworm-slim AS wallet
WORKDIR /app/deploy/railway/wallet-auth
COPY deploy/railway/wallet-auth/package.json deploy/railway/wallet-auth/package-lock.json ./
RUN npm ci --ignore-scripts
COPY deploy/railway/wallet-auth/browser.js deploy/railway/wallet-auth/verify.js ./
RUN npm run build

FROM python:3.13-slim-trixie AS mcp
COPY deploy/railway/requirements-mcp.txt /tmp/
RUN python -m pip install --no-cache-dir --only-binary=:all: --target=/opt/mcp -r /tmp/requirements-mcp.txt

RUN python -m pip install --no-cache-dir --only-binary=:all: --target=/opt/voice websockets==16.0 cryptography==51.0.1

FROM debian:trixie-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates python3 python3-tk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=mcp /opt/mcp /opt/mcp
COPY --from=mcp /opt/voice /opt/voice
ENV PYTHONPATH=/opt/voice
COPY --from=proxy /usr/bin/caddy /usr/bin/caddy
COPY spark_web ./spark_web
COPY --from=wallet /usr/local/bin/node /usr/local/bin/node
COPY --from=wallet /app/spark_web/static/wallet-auth.js ./spark_web/static/
COPY --from=wallet /app/spark_web/wallet-auth-verify.cjs ./spark_web/
COPY knowledge ./knowledge
COPY spark_task_tracker.py build_knowledge_index.py committee_phrasing_skill.md ./
# Fail the build if a packaging change brings retired connectors back.
RUN for file in notion_workspace.json notion_preview.json spark_web/notion.py \
        spark_web/notion_preview.py spark_web/notion_confirmation.py spark_web/workflows.py; do \
      test ! -e "$file" || exit 1; \
    done
COPY deploy/railway/Caddyfile deploy/railway/start.py ./deploy/railway/

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 XDG_DATA_HOME=/tmp/caddy-data XDG_CONFIG_HOME=/tmp/caddy-config
CMD ["python3", "deploy/railway/start.py"]
