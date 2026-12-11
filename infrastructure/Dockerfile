FROM python:3.14.5-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/backend

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt \
    && groupadd --gid 10001 colorreality \
    && useradd --uid 10001 --gid 10001 --no-create-home colorreality \
    && install -d -m 0700 -o colorreality -g colorreality /var/lib/colorreality/blobs

COPY backend/app ./app
COPY backend/alembic.ini ./
COPY database/migrations /app/database/migrations
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
