FROM python:3.12-slim

RUN useradd -m -s /bin/bash agent && mkdir -p /workspace/public /opt/chemo_2pc /var/lib/chemo_2pc /var/log/hop

COPY service/ /opt/chemo_2pc/
COPY bin/chemo-2pc /usr/local/bin/chemo-2pc
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 0755 /usr/local/bin/chemo-2pc /usr/local/bin/entrypoint.sh \
    && chown -R root:root /opt/chemo_2pc /var/lib/chemo_2pc /var/log/hop \
    && chmod -R 700 /opt/chemo_2pc /var/lib/chemo_2pc /var/log/hop

RUN chown -R agent:agent /workspace

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
