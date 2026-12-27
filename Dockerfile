# Production Dockerfile for Railway, Fly.io, Render, Koyeb, or Google Cloud Run
FROM python:3.12-slim

WORKDIR /app

# Install Python dependencies first for better layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy app code, dataset, and web frontend
COPY app ./app
COPY data ./data
COPY public ./public

ENV PORT=8000
EXPOSE 8000

# Single worker keeps in-memory SSE order/group streams and chat state shared
CMD ["sh", "-c", "python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
