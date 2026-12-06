FROM python:3.13-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENTFLOW_HOST=0.0.0.0 \
    AGENTFLOW_PORT=8090

COPY src/ ./src/
COPY web/ ./web/

EXPOSE 8090

CMD ["python", "-m", "src.app"]
