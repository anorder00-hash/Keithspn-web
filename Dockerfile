FROM python:3.12-slim
WORKDIR /app
COPY feeds.py server.py apple.py control.py link_scan.py broadcast.py apple-teams.json ./
COPY static ./static
RUN apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates && rm -rf /var/lib/apt/lists/* && mkdir -p /data
ENV HOST=0.0.0.0 PORT=8080 SPORTS_DECK_DB=/data/keithspn.sqlite3 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "server.py"]
