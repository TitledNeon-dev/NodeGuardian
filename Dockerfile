FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WEB_HOST=0.0.0.0 \
    WEB_PORT=8000

WORKDIR /app

# Утилита ping нужна для инструмента ping_host, tzdata — для часовых поясов.
RUN apt-get update \
    && apt-get install -y --no-install-recommends iputils-ping tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY agent ./agent
COPY scripts_whitelist ./scripts_whitelist

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["python", "-m", "app.main"]
