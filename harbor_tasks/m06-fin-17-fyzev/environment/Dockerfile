FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/muni_2pc /var/lib/muni_2pc /var/log/hop /run/muni-2pc

COPY service/ /opt/muni_2pc/
COPY bin/muni-2pc /usr/local/bin/muni-2pc
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown root:root /usr/local/bin/muni-2pc /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/muni-2pc /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/muni_2pc /var/lib/muni_2pc /var/log/hop /run/muni-2pc \
    && chmod -R 700 /opt/muni_2pc /var/lib/muni_2pc /var/log/hop \
    && chmod 0755 /run/muni-2pc

RUN chown -R agent:agent /workspace

WORKDIR /workspace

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
