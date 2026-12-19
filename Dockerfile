# Hoshiko server image: `hoshiko serve` with its data directory on a volume.
#
#   docker build -t hoshiko .
#   docker run -d --init --name hoshiko -p 8787:8787 -p 127.0.0.1:8788:8788 \
#       -v hoshiko-data:/data -v "$PWD/apps:/apps:ro" hoshiko
#   docker exec hoshiko hoshiko deploy /apps/my-app --data-dir /data
#
# Port 8788 is the admin dashboard and remote-deploy API. It speaks plain HTTP inside the
# container, so publish it on the host's loopback only and put an HTTPS proxy in front:
#   docker exec hoshiko hoshiko console-setup --data-dir /data   (first dashboard account)
#   docker exec hoshiko hoshiko token create laptop --data-dir /data
#   hoshiko deploy --remote https://deploy.example.com   (with HOSHIKO_TOKEN set)
#
# Applications are not baked into the image: each `hoshiko deploy` builds its own virtual
# environment (from the app's requirements.lock) inside /data, so apps can be added and
# upgraded without rebuilding or restarting the container.
FROM python:3.13-slim@sha256:cf20bb3fefbf62d66eeab943c46dedc1f9258a34420d874a52e6316667b50d2d

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/hoshiko
COPY requirements-server.lock ./
RUN pip install --require-hashes --only-binary=:all: -r requirements-server.lock
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-deps --no-build-isolation . && pip check \
    && rm -rf /opt/hoshiko/src /opt/hoshiko/build

# The supervisor and every `hoshiko` management command must run as the same user:
# the management socket only accepts its own user.
RUN useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin hoshiko \
    && mkdir -p /apps \
    && install -d -m 0700 -o hoshiko -g hoshiko /data
USER hoshiko

VOLUME ["/data"]
EXPOSE 8787 8788
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=3 \
    CMD ["hoshiko", "health", "ready", "--data-dir", "/data"]

ENTRYPOINT ["hoshiko"]
CMD ["serve", "--data-dir", "/data", "--host", "0.0.0.0", "--port", "8787", \
     "--admin", "0.0.0.0:8788", "--admin-allow-plain-http"]
