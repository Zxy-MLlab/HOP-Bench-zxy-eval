FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/colddb/service /var/lib/colddb /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/colddb /var/lib/colddb /var/log/hop \
    && chmod -R 700 /opt/colddb /var/lib/colddb /var/log/hop

COPY service/freezer_daemon.py /opt/colddb/service/freezer_daemon.py
COPY service/init_freezer_db.py /opt/colddb/service/init_freezer_db.py
COPY service/freezer_sql.py /usr/local/bin/freezer-sql
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 700 /opt/colddb/service/freezer_daemon.py /opt/colddb/service/init_freezer_db.py \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/freezer-sql

RUN chown -R agent:agent /workspace


RUN install -d -m 0755 /run/hop-gates
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8952/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
