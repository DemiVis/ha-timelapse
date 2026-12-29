# The base image is set here, not in build.yaml (deprecated by the Supervisor). It is the
# official multi-arch Python image, so the same file works for the HA app (aarch64) and for a
# local Docker Desktop test (amd64). The Supervisor's BUILD_FROM build-arg is deliberately unused:
# its default HA base image has no Python.
# Alpine 3.25 has ffmpeg 9; recording needs its hybrid MP4 mode (ffmpeg 7.1 or newer, see app/mp4.py).
FROM docker.io/library/python:3.13-alpine3.25

RUN apk add --no-cache ffmpeg tzdata

WORKDIR /opt/addon
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ARG BUILD_VERSION=dev
ENV APP_VERSION=${BUILD_VERSION} \
    PYTHONUNBUFFERED=1

ENTRYPOINT ["python3", "-m", "app"]
CMD ["run"]
