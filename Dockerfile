FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Asia/Taipei \
    CINEPASS_DB=/state/cinepass.sqlite3 CINEPASS_DEMO=0
WORKDIR /app
COPY backend/requirements.txt backend/
RUN python -m pip install --disable-pip-version-check --no-cache-dir -r backend/requirements.txt \
    && install -d -m 0700 -o 10001 -g 10001 /state
COPY backend/ backend/
COPY frontend/ frontend/
COPY data/ data/
COPY deploy/dbcopy.py deploy/
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "flask", "--app", "backend.app:create_app", "run", "--host=0.0.0.0", "--port=8080", "--no-reload", "--no-debugger"]
