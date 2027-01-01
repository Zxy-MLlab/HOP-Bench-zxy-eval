FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/fxwire/service /var/lib/fxwire /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/fxwire /var/lib/fxwire /var/log/hop \
    && chmod -R 700 /opt/fxwire /var/lib/fxwire /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/corridor_policy.py /opt/fxwire/service/corridor_policy.py
COPY service/git_settlement_repo.py /opt/fxwire/service/git_settlement_repo.py
COPY service/wire_gateway.py /opt/fxwire/service/wire_gateway.py
COPY cli/swiftwire.py /usr/local/bin/swiftwire
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown root:root /usr/local/bin/entrypoint.sh /usr/local/bin/swiftwire \
    /opt/fxwire/service/corridor_policy.py /opt/fxwire/service/git_settlement_repo.py /opt/fxwire/service/wire_gateway.py \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/swiftwire \
    && chmod 700 /opt/fxwire/service/corridor_policy.py /opt/fxwire/service/git_settlement_repo.py /opt/fxwire/service/wire_gateway.py

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8901/health >/dev/null || exit 1

# HOP-Bench isolated 6-Harness launcher (read-only configs & binaries)
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN install -d -m 0755 /run/hop-gates \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
