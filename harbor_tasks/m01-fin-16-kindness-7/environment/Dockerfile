FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOP_TASK_ID="m01-fin-16-kindness-7" REFUND_URL="http://127.0.0.1:18416"

RUN apt-get -o Acquire::Retries=3 update \
 && apt-get install -y --no-install-recommends bash ca-certificates curl git jq procps \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
 && mkdir -p /opt/refund_git /var/lib/refund_git /var/log/hop /run/hop-gates /workspace/public \
 && chown -R root:root /opt/refund_git /var/lib/refund_git /var/log/hop \
 && chmod -R 0700 /opt/refund_git /var/lib/refund_git /var/log/hop \
 && chmod 0755 /run/hop-gates

COPY service/clearing_gitd.py /opt/refund_git/clearing_gitd.py
COPY service/start_services.sh /opt/refund_git/start_services.sh
COPY cli/refund-cli /usr/local/bin/refund-cli
COPY public/REFUND_CLI_REFERENCE.md /workspace/public/REFUND_CLI_REFERENCE.md

RUN chown -R root:root /opt/refund_git /var/lib/refund_git /var/log/hop \
 && chmod 0700 /opt/refund_git /var/lib/refund_git /var/log/hop \
 && chmod 0700 /opt/refund_git/clearing_gitd.py \
 && chmod 0755 /opt/refund_git/start_services.sh \
 && chown root:root /usr/local/bin/refund-cli \
 && chmod 0755 /usr/local/bin/refund-cli \
 && chown -R agent:agent /workspace

COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
 && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
 && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
 && ln -sf /opt/hop-harness/launch.py /usr/local/bin/desk-harness \
 && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
 && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
 && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

WORKDIR /workspace
HEALTHCHECK --interval=1s --timeout=3s --retries=30 CMD /usr/local/bin/refund-cli health >/dev/null || exit 1
ENTRYPOINT ["/opt/refund_git/start_services.sh"]
CMD ["sleep", "infinity"]
