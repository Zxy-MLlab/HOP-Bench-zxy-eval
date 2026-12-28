FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -m -s /bin/bash agent && useradd -r -s /usr/sbin/nologin records \
 && install -d -m 0700 -o records /var/lib/records \
 && install -d -m 0750 -g records /opt/records \
 && install -d -m 1775 -g agent /workspace
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm tmux && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
COPY public/ /workspace/archive/
COPY desk.py /usr/local/lib/python3.12/site-packages/desk.py
COPY service/ /opt/records/
RUN chmod 1775 /workspace && chgrp agent /workspace && chmod -R a=rX /workspace/archive \
 && chmod 755 /usr/local/lib/python3.12/site-packages/desk.py \
 && ln -s /usr/local/lib/python3.12/site-packages/desk.py /usr/local/bin/desk \
 && chown -R root:records /opt/records && chmod 750 /opt/records && chmod 640 /opt/records/*
ENTRYPOINT ["bash","/opt/records/start.sh"]
CMD ["sleep","infinity"]
