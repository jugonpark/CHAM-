FROM python:3.13-slim
WORKDIR /app
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CHAM_CONTAINER=1
COPY requirements.lock ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.lock
COPY src/cham/__init__.py src/cham/models.py src/cham/grounding.py src/cham/korean_extractor.py src/cham/matching.py /app/src/cham/
COPY server.py ./
USER 65532:65532
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3)"
CMD ["python", "-B", "server.py"]
