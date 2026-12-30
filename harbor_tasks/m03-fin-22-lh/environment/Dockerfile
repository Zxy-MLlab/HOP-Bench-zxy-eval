FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/margpf/service /var/lib/margpf /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/margpf /var/lib/margpf /var/log/hop \
    && chmod -R 700 /opt/margpf /var/lib/margpf /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/margin_engine.py /opt/margpf/service/margin_engine.py
COPY service/haircut_book.py /opt/margpf/service/haircut_book.py
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 755 /usr/local/bin/entrypoint.sh \
    && chmod 700 /opt/margpf/service/margin_engine.py /opt/margpf/service/haircut_book.py

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8902/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
