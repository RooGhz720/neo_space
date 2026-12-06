# Multi-arch image (linux/arm64, linux/arm/v7, linux/amd64) berbasis Debian Bookworm
FROM python:3.12-slim-bookworm

WORKDIR /app

# Gunakan paket biner Debian Bookworm + docker.io untuk Docker CLI (stabil di ARM & x86)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    docker.io \
    python3-flask \
    python3-psutil \
    python3-yaml \
    python3-jwt \
    python3-bcrypt \
    python3-pil \
    python3-waitress \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefer-binary -r requirements.txt

COPY . .

ENV CASALITE_HOST=0.0.0.0
ENV CASALITE_PORT=8080
ENV CASALITE_DATA_DIR=/app/data

EXPOSE 8080

CMD ["python", "app.py"]
