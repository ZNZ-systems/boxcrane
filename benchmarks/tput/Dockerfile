# bench.py builds this: the server of stream.c and nothing else.
FROM scratch
ARG ARCH=arm64
COPY bin/stream-linux-${ARCH} /stream
EXPOSE 8000
ENTRYPOINT ["/stream", "serve", "0.0.0.0:8000"]
