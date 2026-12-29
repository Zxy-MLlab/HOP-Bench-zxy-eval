FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/cbk_2pc /var/lib/cbk_2pc /var/log/hop

COPY service/ /opt/cbk_2pc/
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/cbk_2pc /var/lib/cbk_2pc /var/log/hop \
    && chmod -R 700 /opt/cbk_2pc /var/lib/cbk_2pc /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
