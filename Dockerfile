FROM bluenviron/mediamtx:1.23.0@sha256:f4834aaaae8fc4ddd120c19e2355d970a3d261202a9050c4fa69e56c55ef8b4a AS media

FROM debian:trixie-slim
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends \
        ca-certificates ffmpeg fonts-dejavu-core python3 python3-requests \
    && rm -rf /var/lib/apt/lists/*

COPY --from=media /mediamtx /usr/local/bin/mediamtx
WORKDIR /app
RUN install -d -o 65534 -g 65534 -m 0700 /data
COPY server.py status.py metrics.py settings.py web.py ./
COPY web/ ./web/

USER 65534:65534
EXPOSE 8554/tcp 8889/tcp 8189/udp
ENTRYPOINT ["python3", "-B", "-u", "server.py"]
