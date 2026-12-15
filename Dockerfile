# 多阶段：node 构建前端 → python 运行
FROM node:20-alpine AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json* ./
RUN npm ci 2>/dev/null || npm install
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    NGINXVIEW_HOME=/data \
    NGINXVIEW_WEB=/app/web/dist \
    NGINXVIEW_ADMIN_HOST=0.0.0.0 \
    NGINXVIEW_ADMIN_PORT=8000 \
    NGINXVIEW_BIND=0.0.0.0

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /app/src
COPY --from=web /src/web/dist /app/web/dist

RUN mkdir -p /data
VOLUME ["/data"]

# 8000 控制台；其余是示例数据面端口，按你实际配置的站点端口映射
EXPOSE 8000 80 8080 8081 8082 8085 13306

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2).status==200 else 1)"

ENTRYPOINT ["nginx-view"]
CMD ["--host", "0.0.0.0", "--port", "8000", "--home", "/data"]
