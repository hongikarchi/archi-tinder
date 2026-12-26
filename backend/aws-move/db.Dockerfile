# PostgreSQL 17.12 with one exact pgvector version. The pgvector project's own images carry older 17.x servers,
# so only its compiled extension is taken from them (same major version, same Debian release).
ARG PGVECTOR
FROM pgvector/pgvector:${PGVECTOR}-pg17 AS vector

FROM postgres:17.12-bookworm
COPY --from=vector /usr/lib/postgresql/17/lib/vector.so /usr/lib/postgresql/17/lib/
COPY --from=vector /usr/share/postgresql/17/extension/vector* /usr/share/postgresql/17/extension/
# On Neon and RDS the admin, who is no superuser, may create this extension. `trusted` is the local equivalent.
RUN echo "trusted = true" >> /usr/share/postgresql/17/extension/vector.control
