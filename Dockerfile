FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml .
COPY relaybox relaybox
RUN pip install --no-cache-dir .
USER 65534
