# Go API (public backend). Build context: the repository root.
#   docker build -f apps/api/Dockerfile -t saoke-api .
FROM golang:1.27-alpine AS build
WORKDIR /src
COPY apps/api/go.mod apps/api/go.sum ./
RUN go mod download
COPY apps/api/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/api .

FROM alpine:3.22
RUN apk add --no-cache ca-certificates tzdata \
    && adduser -D -u 1000 app && mkdir -p /data && chown 1000:1000 /data
COPY --from=build /out/api /usr/local/bin/api
COPY apps/web /web
# same uid as the OCR workers: both write job files to the shared /data volume
USER 1000
ENV DATA_DIR=/data WEB_DIR=/web PORT=8000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD wget -qO- http://127.0.0.1:8000/health >/dev/null || exit 1
CMD ["api"]
