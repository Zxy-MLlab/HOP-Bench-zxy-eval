FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/soctl/service /var/lib/soctl /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/soctl /var/lib/soctl /var/log/hop \
    && chmod -R 700 /opt/soctl /var/lib/soctl /var/log/hop

COPY service/soc_timeline_daemon.py /opt/soctl/service/soc_timeline_daemon.py
COPY service/soc_timeline_data.py /opt/soctl/service/soc_timeline_data.py
COPY service/soc_timeline_cli.py /usr/local/bin/soc-timeline
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 700 /opt/soctl/service/soc_timeline_daemon.py /opt/soctl/service/soc_timeline_data.py \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/soc-timeline

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8965/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
