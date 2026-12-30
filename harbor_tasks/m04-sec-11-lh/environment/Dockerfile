FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/egr_stream /var/lib/egr_stream /var/log/hop

COPY service/ /opt/egr_stream/
COPY bin/egr-stream /usr/local/bin/egr-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/egr-stream /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/egr_stream /var/lib/egr_stream /var/log/hop \
    && chmod -R 700 /opt/egr_stream /var/lib/egr_stream /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
