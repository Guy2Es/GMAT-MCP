# syntax=docker/dockerfile:1.7
# GMAT worker image: GMAT R2026a, headless, driven through its Python API.
#
#   docker build -t gmat-worker -f docker/worker/Dockerfile .      (from the repository root)
#   docker run --rm -v <job_dir>:/job gmat-worker /job
#
# The entry point is core/runner/worker.py: it runs /job/mission.script and
# writes /job/result.json. core.runner drives it (backend "docker").

ARG PY=312

# --- Stage 1: unpack the release and strip everything a headless run never loads.
FROM ubuntu:24.04 AS gmat
ARG GMAT_RELEASE=R2026a
ARG GMAT_SHA256=fe124b4a606b2e3b704a6fbb1c37b87598d5df0d18cb661c304b5f60074a7754
ARG PY

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 \
 && rm -rf /var/lib/apt/lists/*

ADD --checksum=sha256:${GMAT_SHA256} \
    https://downloads.sourceforge.net/project/gmat/GMAT/GMAT-${GMAT_RELEASE}/gmat-ubuntu-x64-${GMAT_RELEASE}.tar.gz \
    /tmp/gmat.tar.gz

# Dropped: the GUI (wx/OSG libraries in lib/, GUI executables, the MATLAB and
# OpenFrames plugins, which need GTK and OpenGL), docs, samples, and the
# Python bindings for interpreters other than the image's.
RUN mkdir /tmp/x && tar xzf /tmp/gmat.tar.gz -C /tmp/x \
 && mv /tmp/x/GMAT/${GMAT_RELEASE} /opt/gmat && cd /opt/gmat \
 && rm -rf lib docs samples matlab \
    bin/GMAT-${GMAT_RELEASE} bin/GMAT_Beta bin/osg* bin/*.jar bin/*java*.so bin/*.m \
    plugins/libMatlabInterface.so plugins/libOpenFramesInterface.so* plugins/libOVtoOFI.so* \
 && find bin/gmatpy -mindepth 1 -maxdepth 1 -name '_py*' ! -name "_py${PY}" -exec rm -rf {} + \
 && find plugins -name 'libPythonInterface_py*' ! -name "libPythonInterface_py${PY}.so*" -delete \
 && sed -i -E 's#^(PLUGIN\s*=\s*\.\./plugins/lib(MatlabInterface|OpenFramesInterface|OVtoOFI))#\# \1#' \
    bin/gmat_startup_file.txt \
 && cd api && python3 BuildApiStartupFile.py

# --- Stage 2: runtime.
FROM ubuntu:24.04
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 libpython3.12 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=gmat /opt/gmat /opt/gmat
ENV GMAT_INSTALL=/opt/gmat \
    LD_LIBRARY_PATH=/opt/gmat/bin \
    PYTHONUNBUFFERED=1

# Unprivileged by default; the runner passes --user <host uid> on Linux hosts.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin gmat
USER gmat
WORKDIR /job
COPY core/runner/worker.py /opt/worker/worker.py
ENTRYPOINT ["python3", "/opt/worker/worker.py"]
