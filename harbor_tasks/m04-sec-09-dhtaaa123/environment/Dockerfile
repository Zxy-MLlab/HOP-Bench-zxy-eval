FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/sbom_stream /var/lib/sbom_stream /var/log/hop

COPY service/ /opt/sbom_stream/
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/sbom_stream /var/lib/sbom_stream /var/log/hop \
    && chmod -R 700 /opt/sbom_stream /var/lib/sbom_stream /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
