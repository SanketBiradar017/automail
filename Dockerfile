FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY frontend ./frontend
RUN useradd -m app && mkdir -p /data/tokens /data/attachments && chown -R app /data /app
USER app
ENV TOKEN_DIRECTORY=/data/tokens ATTACHMENTS_ROOT=/data/attachments
EXPOSE 8000
# ONE worker: OAuth state and the APScheduler run in-process.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
