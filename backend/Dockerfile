FROM python:3.14.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium

COPY backend/app ./app

ENV HOST=0.0.0.0 \
    RELOAD=false \
    STORAGE_DIR=/var/data

EXPOSE 8000

CMD ["python", "-m", "app.serve"]
