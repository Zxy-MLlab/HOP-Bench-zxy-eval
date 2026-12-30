FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/iam_stream /var/lib/iam_stream /var/log/hop

COPY service/ /opt/iam_stream/
COPY bin/iam-stream /usr/local/bin/iam-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/iam-stream /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/iam_stream /var/lib/iam_stream /var/log/hop \
    && chmod -R 700 /opt/iam_stream /var/lib/iam_stream /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
