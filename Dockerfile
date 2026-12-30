FROM python:3.15-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
RUN apt-get update && apt-get install -y --no-install-recommends libarchive13 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home archive
COPY *.py ./
USER archive
CMD ["python", "server.py"]
