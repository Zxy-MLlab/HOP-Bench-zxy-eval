FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/cve_archive /var/lib/cve_archive /var/log/hop

COPY service/ /opt/cve_archive/
COPY bin/cve-archive /usr/local/bin/cve-archive
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/cve-archive /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/cve_archive /var/lib/cve_archive /var/log/hop \
    && chmod -R 700 /opt/cve_archive /var/lib/cve_archive /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
