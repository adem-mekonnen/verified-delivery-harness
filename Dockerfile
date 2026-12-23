FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*'

WORKDIR /harness

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ARG LLM_MODEL=""
ENV LLM_MODEL=$LLM_MODEL
# Runtime knobs (override with docker run -e):
#   SIMHOURS_MODEL_<ROLE>_MODEL / _BASE_URL / _API_KEY — model router
#   SIMHOURS_GIT_REMOTE — git push target for workspace repos
#   SIMHOURS_WORKDIR — root for workspaces/, data/, records (default /harness)
ENV PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8080 HOLDOUTS_DIR=/var/lib/verified-delivery-holdouts \
    SIMHOURS_GIT_REMOTE="" SIMHOURS_WORKDIR=""

RUN mkdir -p /harness/data /harness/workspaces /var/lib/verified-delivery-holdouts \
    && chmod 777 /harness/data /harness/workspaces /var/lib/verified-delivery-holdouts

EXPOSE 8080
ENTRYPOINT ["python", "-m", "src.main", "--transport", "https"]