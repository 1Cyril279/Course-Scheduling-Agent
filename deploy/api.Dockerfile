FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml requirements.lock LICENSE ./
RUN pip install --no-cache-dir -r requirements.lock
COPY backend backend
COPY apps apps
COPY migrations migrations
COPY alembic.ini ./
COPY scripts scripts
RUN pip install --no-cache-dir --no-deps .
CMD ["sh", "-c", "alembic upgrade head && uvicorn apps.api.main:app --host 0.0.0.0 --port 8000"]
