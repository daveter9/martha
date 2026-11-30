# The "martha host" of the acceptance environment: Ubuntu 26.04 like production, with the
# docker CLI talking to the sandbox's docker daemon. /opt/homeassistant, /var/lib/martha and
# /etc/martha are bind-mounted from the same paths on the sandbox host, so the paths in
# docker-compose.yml and martha_ha.py resolve identically for the daemon.
FROM ubuntu:26.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        python3 docker-cli docker-compose-v2 zstd ca-certificates curl hostname tzdata git \
    && rm -rf /var/lib/apt/lists/*
COPY stubs/systemctl /usr/local/bin/systemctl
ENV TZ=Europe/Amsterdam
# setup_p1.py (run by deploy.sh without --port) looks for one USB serial adapter; the
# simulated meter is on socket://127.0.0.1:2001, so a placeholder makes the lookup pass once
# the DSMR entry exists.
CMD ["sh", "-c", "mkdir -p /dev/serial/by-id && ln -sf /dev/ttyUSB0 /dev/serial/by-id/usb-acc-p1-if00-port0 && exec sleep infinity"]
