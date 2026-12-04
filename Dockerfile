# Product analyst agent. The image holds the engine only; the company profile,
# secrets, repository clones, scrubbed logs and state are mounted at run time.
FROM python:3.12-slim

# git: repository clones for the code tools. openssh-client: SSH deploy keys for
# private repositories. No Docker CLI or socket: the container cannot control the host.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 analyst \
    && mkdir -p /data /repos /logs /profile \
    && chown analyst:analyst /data /repos

WORKDIR /app
COPY pyproject.toml README.md constraints.txt ./
COPY analyst ./analyst
COPY examples ./examples
# constraints.txt pins the tested dependency versions (anthropic 2.17 for the harness).
RUN pip install --no-cache-dir -c constraints.txt .

USER analyst
ENV ANALYST_PROFILE_DIR=/profile \
    ANALYST_DATA_DIR=/data \
    ANALYST_REPOS_DIR=/repos \
    ANALYST_LOGS_DIR=/logs \
    PYTHONUNBUFFERED=1

# The service touches /data/heartbeat after every monitor pass; healthy while the
# file is under an hour old (keep schedule.monitor_interval_min at 60 or less).
HEALTHCHECK --interval=60s --timeout=5s --start-period=120s --retries=3 \
    CMD ["python", "-c", "import os,sys,time; sys.exit(0 if time.time()-os.path.getmtime('/data/heartbeat') < 3600 else 1)"]

CMD ["analyst", "run"]
