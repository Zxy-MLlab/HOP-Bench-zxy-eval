FROM python:3.12-slim
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
 && apt-get -o Acquire::Retries=3 update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends postgresql postgresql-client nodejs npm tmux \
 && rm -rf /var/lib/apt/lists/* \
 && pg_dropcluster --stop $(ls /usr/lib/postgresql | head -n1) main || true
RUN pip install --no-cache-dir 'psycopg[binary]==3.2.6' pandas==2.2.3 numpy==2.2.4

ENV PGDATABASE=desk PGHOST=/var/run/postgresql PYTHONDONTWRITEBYTECODE=1
RUN useradd -m -s /bin/bash agent && install -d -m 1775 -g agent /workspace \
 && install -d -m 750 -g postgres /opt/desk
WORKDIR /workspace
COPY public/ /workspace/
COPY --chown=root:postgres service/ /opt/desk/
RUN chmod 1775 /workspace && chgrp agent /workspace \
 && chmod 755 /workspace/archive && chmod 644 /workspace/archive/* /workspace/*.md \
 && chmod 750 /opt/desk /opt/desk/start_services.sh && chmod 640 /opt/desk/*.sql /opt/desk/*.py /opt/desk/*.json

# HOP-Bench isolated 4-Harness launcher (read-only configs & binaries)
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
ENTRYPOINT ["/opt/desk/start_services.sh"]
CMD ["sleep", "infinity"]
