FROM python:3.12-slim

WORKDIR /app
ENV PYTHONPATH=/app

# System deps: curl for health checks, gcc for some Python packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies first (layer cache)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# No CMD — each service sets its own command in docker-compose
