# Hoshiko server image: `hoshiko serve` with its data directory on a volume.
#
#   docker build -t hoshiko .
#   docker run -d --init --name hoshiko -p 8787:8787 -p 127.0.0.1:8788:8788 \
#       -v hoshiko-data:/data -v "$PWD/apps:/apps:ro" hoshiko
#   docker exec hoshiko hoshiko deploy /apps/my-app --data-dir /data
#
# Port 8788 is the admin dashboard and remote-deploy API. It speaks plain HTTP inside the
# container, so publish it on the host's loopback only and put an HTTPS proxy in front:
#   docker exec hoshiko hoshiko token create laptop --data-dir /data
#   hoshiko deploy --remote https://deploy.example.com   (with HOSHIKO_TOKEN set)
#
# Applications are not baked into the image: each `hoshiko deploy` builds its own virtual
# environment (from the app's requirements.lock) inside /data, so apps can be added and
# upgraded without rebuilding or restarting the container.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /opt/hoshiko
COPY pyproject.toml README.md ./
COPY src ./src
COPY scripts ./scripts
# Bundle the dashboard's code editor (Monaco) so it works without internet access in the browser.
# Build with --build-arg BUNDLE_MONACO=0 to load it from jsDelivr instead.
ARG BUNDLE_MONACO=1
RUN if [ "$BUNDLE_MONACO" = "1" ]; then python scripts/vendor_monaco.py; fi \
    && pip install . && rm -rf /opt/hoshiko/src /opt/hoshiko/build /opt/hoshiko/scripts

# The supervisor and every `hoshiko` management command must run as the same user:
# the management socket only accepts its own user.
RUN useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin hoshiko \
    && mkdir -p /data /apps \
    && chown hoshiko:hoshiko /data
USER hoshiko

VOLUME ["/data"]
EXPOSE 8787 8788
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=3 \
    CMD ["hoshiko", "health", "ready", "--data-dir", "/data"]

ENTRYPOINT ["hoshiko"]
CMD ["serve", "--data-dir", "/data", "--host", "0.0.0.0", "--port", "8787", \
     "--admin", "0.0.0.0:8788", "--admin-allow-plain-http"]
