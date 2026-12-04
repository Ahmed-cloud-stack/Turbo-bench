FROM python:3.11.9-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    tmux \
    && command -v tmux && tmux -V \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY deployed_program.py /app/deployed_program.py
COPY samples /app/samples
RUN chmod 0644 /app/deployed_program.py
