FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
COPY server/requirements.txt /srv/requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home hermescalls \
    && mkdir -p /data && chown 10001:10001 /data
COPY server /srv/server
COPY live /srv/live
USER 10001:10001
CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8877", "--workers", "1", "--ws", "websockets", "--ws-max-size", "32768", "--no-proxy-headers"]
