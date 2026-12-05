FROM alpine:3.20

ARG PG_MAJOR=16
ENV PG_MAJOR=${PG_MAJOR}

# ติดตั้ง client และ server major เดียวกัน เพื่อให้ restore drill บูตฐานที่กู้คืนได้
RUN apk add --no-cache \
    postgresql${PG_MAJOR} \
    postgresql${PG_MAJOR}-client \
    bash \
    curl \
    jq \
    coreutils \
    gzip \
    python3 \
    py3-pip \
    su-exec

WORKDIR /app

# จัดเตรียมโครงสร้างไดเรกทอรีจัดเก็บ
RUN mkdir -p /var/backups/wal_archive \
             /var/backups/base_backups \
             /app/evidence \
             /app/scripts \
             /app/config

COPY entrypoint.sh /app/entrypoint.sh
COPY scripts/ /app/scripts/
COPY config/ /app/config/

RUN chmod +x /app/entrypoint.sh /app/scripts/*.sh /app/scripts/*.py

VOLUME ["/var/backups/wal_archive", "/var/backups/base_backups", "/app/evidence"]

ENTRYPOINT ["/app/entrypoint.sh"]
