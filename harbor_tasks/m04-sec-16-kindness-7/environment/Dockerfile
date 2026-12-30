FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/hsm_stream /var/lib/hsm_stream /var/log/hop

COPY service/ /opt/hsm_stream/
COPY bin/hsm-stream /usr/local/bin/hsm-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/hsm-stream /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/hsm_stream /var/lib/hsm_stream /var/log/hop \
    && chmod -R 700 /opt/hsm_stream /var/lib/hsm_stream /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
