FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*'

WORKDIR /harness

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ARG LLM_MODEL=""
ENV LLM_MODEL=$LLM_MODEL
ENV PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8080 HOLDOUTS_DIR=/var/lib/verified-delivery-holdouts

RUN mkdir -p /harness/data /harness/workspaces /var/lib/verified-delivery-holdouts \
    && chmod 777 /harness/data /harness/workspaces /var/lib/verified-delivery-holdouts

EXPOSE 8080
ENTRYPOINT ["python", "-m", "src.main", "--transport", "https"]