FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /workspace/public /opt/etf_cert /var/lib/etf_cert /var/log/hop

COPY service/ /opt/etf_cert/
COPY bin/etf-cert /usr/local/bin/etf-cert
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/etf-cert /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/etf_cert /var/lib/etf_cert /var/log/hop \
    && chmod -R 700 /opt/etf_cert /var/lib/etf_cert /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
