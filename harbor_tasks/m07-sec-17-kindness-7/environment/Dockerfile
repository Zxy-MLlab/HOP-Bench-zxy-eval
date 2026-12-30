FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/pam_cert/service /var/lib/pam_cert /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/pam_cert /var/lib/pam_cert /var/log/hop \
    && chmod -R 700 /opt/pam_cert /var/lib/pam_cert /var/log/hop

COPY service/pam_data.py /opt/pam_cert/service/pam_data.py
COPY service/pam_daemon.py /opt/pam_cert/service/pam_daemon.py
COPY service/pam_cert_cli.py /usr/local/bin/pam-cert
COPY public/PAM_CERTIFICATION_GUIDE.md /workspace/public/PAM_CERTIFICATION_GUIDE.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/pam_cert /var/lib/pam_cert /var/log/hop \
    && chmod -R 700 /opt/pam_cert /var/lib/pam_cert /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/pam-cert

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9000/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
