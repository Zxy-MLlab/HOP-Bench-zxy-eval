FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/clr2pc/service /var/lib/clr2pc /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/clr2pc /var/lib/clr2pc /var/log/hop \
    && chmod -R 700 /opt/clr2pc /var/lib/clr2pc /var/log/hop

COPY service/clearing_2pc_daemon.py /opt/clr2pc/service/clearing_2pc_daemon.py
COPY service/clearing_batch.py /opt/clr2pc/service/clearing_batch.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 700 /opt/clr2pc/service/clearing_2pc_daemon.py /opt/clr2pc/service/clearing_batch.py \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8963/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
