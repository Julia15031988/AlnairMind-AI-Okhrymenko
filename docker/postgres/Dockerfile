# PostgreSQL 17 on Alpine (the same base as before, so an existing data volume
# stays compatible) plus the pgvector extension, built from a pinned tag.
# JIT bitcode (with_llvm=no) is skipped: it only helps JIT-compiled queries.
FROM postgres:17-alpine
ARG PGVECTOR_VERSION=v0.8.0
RUN apk add --no-cache --virtual .build-deps git build-base \
    && git clone --branch "${PGVECTOR_VERSION}" --depth 1 \
        https://github.com/pgvector/pgvector.git /tmp/pgvector \
    && make -C /tmp/pgvector with_llvm=no \
    && make -C /tmp/pgvector with_llvm=no install \
    && rm -rf /tmp/pgvector \
    && apk del .build-deps
