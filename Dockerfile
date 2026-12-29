FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home archive
COPY *.py ./
USER archive
CMD ["python", "server.py"]
