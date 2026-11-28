# Binaries are cross-compiled on the host by scripts/deploy.sh (bin/linux/<name>)
# and copied in, which avoids re-downloading the Go module graph in Docker.
FROM gcr.io/distroless/static-debian12
ARG TARGET
COPY bin/linux/${TARGET} /app
ENTRYPOINT ["/app"]
