# Source build fallback when the official MinIO container registry is unavailable.
# Keep the release, checksum and bundled LICENSE together when updating.
FROM golang:1.24-bookworm AS build
ARG MINIO_RELEASE=RELEASE.2025-10-15T17-29-55Z
ARG MINIO_SOURCE_SHA256=be6d0bd3696c3a13a35f02d3a0280b64319c67918b4501c5c3d87f96d000085c
WORKDIR /source
RUN test -n "$MINIO_SOURCE_SHA256" \
    && curl --fail --location "https://codeload.github.com/minio/minio/tar.gz/refs/tags/${MINIO_RELEASE}" -o /tmp/minio.tar.gz \
    && echo "$MINIO_SOURCE_SHA256  /tmp/minio.tar.gz" | sha256sum --check \
    && tar xzf /tmp/minio.tar.gz --strip-components=1
RUN CGO_ENABLED=0 go build -trimpath -o /minio .

FROM debian:bookworm-slim
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /minio /usr/local/bin/minio
COPY --from=build /source/LICENSE /usr/share/licenses/minio/LICENSE
ENTRYPOINT ["minio"]
CMD ["server", "/data"]
