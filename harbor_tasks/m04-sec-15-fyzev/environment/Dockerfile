FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/apigw_stream /var/lib/apigw_stream /var/log/hop

COPY service/ /opt/apigw_stream/
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/apigw_stream /var/lib/apigw_stream /var/log/hop \
    && chmod -R 700 /opt/apigw_stream /var/lib/apigw_stream /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
