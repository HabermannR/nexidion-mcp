FROM python:3.12-slim

WORKDIR /app

COPY requirements/ ./
RUN pip install --no-cache-dir --require-hashes -r requirements-dev.lock

COPY server.py oauth.py response_budget.py pytest.ini ./
COPY tests ./tests

CMD ["python", "-m", "pytest", "-q"]
