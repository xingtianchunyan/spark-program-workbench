FROM caddy:2.11.9-alpine AS proxy

FROM debian:trixie-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates python3 python3-tk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=proxy /usr/bin/caddy /usr/bin/caddy
COPY spark_web ./spark_web
COPY knowledge ./knowledge
COPY spark_task_tracker.py committee_phrasing_skill.md notion_workspace.json notion_preview.json ./
COPY deploy/railway/Caddyfile deploy/railway/start.py ./deploy/railway/

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 XDG_DATA_HOME=/tmp/caddy-data XDG_CONFIG_HOME=/tmp/caddy-config
CMD ["python3", "deploy/railway/start.py"]
