FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/icuvent/service /var/lib/icuvent /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/icuvent /var/lib/icuvent /var/log/hop \
    && chmod -R 700 /opt/icuvent /var/lib/icuvent /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/vent_controller.py /opt/icuvent/service/vent_controller.py
COPY service/vent_guard.py /opt/icuvent/service/vent_guard.py
COPY service/icu_wards.py /opt/icuvent/service/icu_wards.py
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 755 /usr/local/bin/entrypoint.sh \
    && chown root:root /opt/icuvent/service/vent_controller.py /opt/icuvent/service/vent_guard.py /opt/icuvent/service/icu_wards.py \
    && chmod 700 /opt/icuvent/service/vent_controller.py /opt/icuvent/service/vent_guard.py /opt/icuvent/service/icu_wards.py

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8908/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
