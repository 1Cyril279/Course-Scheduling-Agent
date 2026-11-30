FROM python:3.11-slim
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml LICENSE ./
COPY deploy/ocr-runtime.lock requirements.lock
ARG PIP_FIND_LINKS
ARG PIP_NO_INDEX=0
RUN --mount=type=cache,id=scheduler-ocr-pip,target=/root/.cache/pip \
    pip install --timeout 120 --retries 5 -r requirements.lock
RUN python -c "from paddleocr import PPStructureV3; PPStructureV3()"
COPY backend/modules/ai_intake/adapters/ocr_profiles.py /tmp/ocr_profiles.py
RUN PYTHONPATH=/tmp python -c "from paddleocr import PPStructureV3; from ocr_profiles import pipeline_options; PPStructureV3(**pipeline_options('cpu'))" \
    && rm /tmp/ocr_profiles.py
# Keep dependency and model layers cached when application code changes.
COPY backend backend
COPY apps apps
COPY migrations migrations
COPY alembic.ini ./
COPY scripts scripts
RUN pip install --no-cache-dir --no-deps .
# Both profiles are in the image. A persistent model mount would mask updated
# image weights on upgrades, so production uses the bundled files directly.
CMD ["celery", "-A", "apps.worker.celery_app", "worker", "--loglevel=INFO", "-Q", "ai"]
