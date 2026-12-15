# Imagen para Render: Python + ffmpeg + yt-dlp.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# ffmpeg es imprescindible: une video+audio y convierte a MP3.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY static ./static

# Render inyecta la variable PORT; hay que escuchar en 0.0.0.0:$PORT.
# Importante: exactamente 1 worker, porque los trabajos se guardan en memoria.
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-3000} --workers 1"]
