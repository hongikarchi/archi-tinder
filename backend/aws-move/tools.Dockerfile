# Everything the scripts need: pg_dump/pg_restore of the target's version, rclone, Python with psycopg2.
FROM rclone/rclone:1.76.1 AS rclone

FROM postgres:17.12-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates python3 python3-psycopg2 python3-numpy python3-dotenv \
    && rm -rf /var/lib/apt/lists/*
COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /aws-move
ENTRYPOINT []
CMD ["sleep", "infinity"]
