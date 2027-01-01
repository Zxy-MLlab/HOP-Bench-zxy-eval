FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/icuvent/service /var/lib/icuvent /var/log/hop /run/icuvent /run/hop-gates /workspace/public /workspace/work \
    && chown -R root:root /opt/icuvent /var/lib/icuvent /var/log/hop \
    && chmod 700 /opt/icuvent /opt/icuvent/service /var/lib/icuvent \
    && chmod 750 /var/log/hop \
    && chmod 755 /run/icuvent /run/hop-gates

COPY service/ward_registry.py /opt/icuvent/service/ward_registry.py
COPY service/peep_rpc_daemon.py /opt/icuvent/service/peep_rpc_daemon.py
COPY cli/ventctl /usr/local/bin/ventctl
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown root:root /opt/icuvent/service/ward_registry.py /opt/icuvent/service/peep_rpc_daemon.py /usr/local/bin/ventctl /usr/local/bin/entrypoint.sh \
    && chmod 700 /opt/icuvent/service/ward_registry.py /opt/icuvent/service/peep_rpc_daemon.py \
    && chmod 755 /usr/local/bin/ventctl /usr/local/bin/entrypoint.sh \
    && chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD /usr/local/bin/ventctl health >/dev/null || exit 1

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
