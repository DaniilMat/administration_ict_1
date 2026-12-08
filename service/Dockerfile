FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .

ENV PORT=8080 \
    PYTHONUNBUFFERED=1
EXPOSE 8080

# один worker, чтобы метрики prometheus_client не разъезжались между процессами
CMD ["gunicorn", "-w", "1", "--threads", "8", "-b", "0.0.0.0:8080", "app:app"]
