FROM python:3.12-slim
LABEL org.opencontainers.image.title="Nexidion MCP" \
      org.opencontainers.image.version="1.5.0"

WORKDIR /app

COPY requirements/requirements.txt requirements/requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY server.py oauth.py response_budget.py ./

# OAuth state (registered clients, tokens) lives here — mount a volume on it.
ENV MCP_STATE_DB=/state/oauth_state.db
VOLUME /state

EXPOSE 5002
CMD ["python", "server.py", "--http"]
