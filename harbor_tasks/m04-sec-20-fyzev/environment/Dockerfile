FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/fw_stream /var/lib/fw_stream /var/log/hop

COPY service/ /opt/fw_stream/
COPY bin/fw-stream /usr/local/bin/fw-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/fw-stream /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/fw_stream /var/lib/fw_stream /var/log/hop \
    && chmod -R 700 /opt/fw_stream /var/lib/fw_stream /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
