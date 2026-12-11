# Builds any of this thesis's own Python components as a container image:
# odte_collector, eac, forecaster (docs/implementation.md's build order).
# None existed before 03/09/2026 -- src/manifests/collector/deployment.yaml
# and src/manifests/eac/deployment.yaml both carried a placeholder image
# (ghcr.io/OWNER/thesis-<component>:0.1.0, "TODO(VERIFY): real build/
# registry in P1"); this is that build.
#
# Deliberately NOT a multi-stage/pip-install build: ADR-0013 (runtime code
# is Python 3.10+, standard library only) means there is nothing to
# resolve. Copying the two source trees straight onto a distroless Python
# base is both correct and the simplest thing that works.
#
# Build: docker build --build-arg PACKAGE=odte_collector -t <tag> .
#        docker build --build-arg PACKAGE=eac -t <tag> .
ARG PACKAGE
FROM gcr.io/distroless/python3-debian12:nonroot
ARG PACKAGE
WORKDIR /app
COPY src/ktwin_common /app/ktwin_common
COPY src/${PACKAGE} /app/${PACKAGE}
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python3"]
