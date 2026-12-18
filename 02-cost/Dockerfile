# cost_lab runtime image. Build context = REPOSITORY ROOT (needs shared/):
#   docker build -f 02-cost/Dockerfile -t cost-lab .
# No credentials or .env are copied (see /.dockerignore); in GKE the pod authenticates
# with Workload Identity via Application Default Credentials.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app
COPY 02-cost/requirements-runtime.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY shared/ /app/shared/
COPY 02-cost/cost_lab/ /app/02-cost/cost_lab/
COPY 02-cost/data/ /app/02-cost/data/
COPY 02-cost/policies/ /app/02-cost/policies/

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin costlab \
    && mkdir -p /tmp/results && chown costlab /tmp/results
USER 10001

WORKDIR /app/02-cost
ENTRYPOINT ["python", "-m", "cost_lab"]
CMD ["list-scenarios"]
