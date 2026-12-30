FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/crl_pub /var/lib/crl_pub /var/log/hop

COPY service/ /opt/crl_pub/
COPY bin/crl-pub /usr/local/bin/crl-pub
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/crl-pub /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/crl_pub /var/lib/crl_pub /var/log/hop \
    && chmod -R 700 /opt/crl_pub /var/lib/crl_pub /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
