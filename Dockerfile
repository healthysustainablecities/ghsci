# syntax=docker/dockerfile:1
#
# GHSCI — optional container build. The supported install is the source one
# (see INSTALL.md); this exists for people who would rather not manage a Python
# 3.12 venv and Node toolchain themselves.
#
#   docker build -t ghsci .
#   docker run --rm -p 127.0.0.1:8000:8000 \
#       -e GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true \
#       -v ghsci-data:/data ghsci
#
# The two flags travel together. With sign-in off the API answers only its own
# machine, and in a container every connection comes from Docker's network, so
# the -e is what lets your browser in; publishing on 127.0.0.1 is what keeps
# everyone else out. The image deliberately does not set the -e itself: then a
# habitual `-p 8000:8000` (every interface) gets a refusal that says what to
# do, instead of a factory reset anyone on the LAN can press. INSTALL.md.
#
# Deliberately minimal. Left OUT of the image and fetched later only if actually
# needed, rather than inflating every download:
#
#   * tippecanoe — optional. Without it applies are still correct; maps use the
#     slower dynamic-MVT path instead of build-once PMTiles. INSTALL.md shows
#     the three-line derived image that adds it.
#   * the DuckDB spatial extension — ~70 MB, fetched by DuckDB itself on first
#     use and cached in the /data volume, so it survives container replacement
#     and is fetched once per volume, not once per image pull.
#   * the libraries' own test suites, and pip/setuptools — pruned below.
#
# What is NOT trimmed, deliberately: the ~130 MB of .pyc bytecode. Installing
# with --no-compile would drop it, but each analysis runs in a fresh subprocess,
# so Python would recompile the geospatial stack on every run rather than once.
#
# The floor is the geospatial stack itself — pyarrow, scipy, DuckDB, GDAL/GEOS
# via pyogrio and rasterio are most of what remains, and they are the product.
# An Alpine base would make this worse, not better: musl has no manylinux
# wheels, so every one of those would build from source.
#
# The deployed shape is ONE process: uvicorn serves the API and the built SPA
# same-origin. Hence one image — no nginx, no Node, no reverse proxy inside it.
# Node appears only as a build stage; nothing at runtime executes JavaScript.

# Base images by digest, not by tag: a tag moves under the same name, so two
# builds of one commit could get different system libraries (and `lts` moved a
# whole Node major). Dependabot's docker entry proposes each new digest in a PR.
# Python 3.12 is CI's interpreter (.python-version); Node 24 is CI's `lts/*`.


# --- stage 1: build the SPA --------------------------------------------------
# Node and node_modules stay in this stage; only the static output is copied out.
FROM node:24-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS web

# The repository's layout, not svelte/ alone: vite.config.ts reads the UI
# languages from ../src/ghsci/i18n/languages.json and the map colours from
# ../src/ghsci/colours.json.
WORKDIR /build/svelte
# .npmrc first: it sets ignore-scripts, which only applies if it is there when
# `npm ci` runs. Copied after, every dependency's install scripts ran.
COPY svelte/package.json svelte/package-lock.json svelte/.npmrc ./
RUN npm ci
COPY src/ghsci/i18n/languages.json /build/src/ghsci/i18n/languages.json
COPY src/ghsci/colours.json /build/src/ghsci/colours.json
COPY svelte/ ./
RUN npm run build


# --- stage 2: install Python dependencies ------------------------------------
# Separate stage so pip's build artifacts and caches never reach the final
# image — only the finished venv is copied.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS pydeps

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PATH="/opt/venv/bin:$PATH"

# A build toolchain, because the pinned dependencies do not all ship a wheel for
# every architecture. On linux/amd64 every one of them does and none of this is
# used; on linux/arm64 three are source-only:
#   cykhash, pyrosm  -> a C/C++ compiler
#   exactextract     -> cmake + GEOS headers (it links libgeos, which is why
#                       libgeos-c1v5 is installed in the runtime stage too)
# It stays in THIS stage; the final image copies only the finished venv.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake libgeos-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv

# Hash-locked: uv.lock rendered with its hashes and the server extra, exactly as
# deploy/release.sh renders it, then installed by pip with --require-hashes. uv
# is copied from its pinned image (Astral's documented way) and stays in this
# stage.
COPY --from=ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b /uv /bin/uv
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --quiet --format requirements.txt --no-emit-project --no-dev \
        --extra server -o requirements.lock.txt \
    && pip install --require-hashes -r requirements.lock.txt

# --no-deps: everything came from the hash-locked file above; installing the
# project itself must not re-resolve anything.
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-deps .

# Prune what a container never uses. ~110 MB, and it happens HERE rather than in
# the final stage because that stage copies only the finished venv — so this is a
# smaller image, not merely a later layer that deletes things.
#
#   library test suites  pandas ships 31 MB of them, scipy 29 MB. Nested at
#                        varying depths (scipy/*/tests), hence no -maxdepth.
#                        Verified no top-level `tests` package exists here, so
#                        this cannot shadow a real import.
#   pip / setuptools     the runtime installs nothing. NOTE this also means
#                        `docker exec … pip install` will not work for debugging.
RUN find /opt/venv -type d -name tests -prune -exec rm -rf {} + \
 && rm -rf /opt/venv/lib/python3.12/site-packages/pip \
           /opt/venv/lib/python3.12/site-packages/setuptools \
           /opt/venv/lib/python3.12/site-packages/pkg_resources


# --- stage 3: runtime --------------------------------------------------------
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime

LABEL org.opencontainers.image.title="GHSCI" \
      org.opencontainers.image.description="Global Healthy and Sustainable City Indicators" \
      org.opencontainers.image.source="https://github.com/healthysustainablecities/ghsci"

# The three system libraries the wheels do NOT vendor. Everything else GDAL,
# GEOS, PROJ and friends need is bundled inside rasterio.libs / pyogrio.libs with
# hashed filenames, resolved by RPATH — those are not missing even though `ldd`
# on the bare file says so.
#
#   libexpat1     GDAL links it for XML parsing and rasterio fails to import
#                 without it. Nothing at startup imports rasterio, so its absence
#                 does NOT show up in a health check — the API comes up perfectly
#                 and the first analysis dies. Verified by importing the full
#                 geospatial stack in the image, which is the only thing that
#                 catches this class of bug.
#   libgomp1      the OpenMP runtime several wheels dlopen lazily.
#   libgeos-c1v5  only loaded where exactextract was built from source against
#                 system GEOS (see the pydeps stage). A few hundred KB, installed
#                 unconditionally so there is one image definition, not two.
#   osmium-tool    accelerated, consumer-complete OSM AOI extraction. The Python
#                 implementation remains a low-memory fallback, but shipping the
#                 measured 60x path makes container and source installs agree.
#
# `git` is deliberately not installed — an image has no checkout to interrogate,
# so ghsci.code_version reads GHSCI_CODE_VERSION, stamped at the end of this file.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libexpat1 libgomp1 libgeos-c1v5 osmium-tool \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 --shell /usr/sbin/nologin ghsci

COPY --from=pydeps /opt/venv    /opt/venv
COPY --from=web    /build/svelte/build /app/web

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data \
    GHSCI_STORAGE__DATA_DIR=/data \
    GHSCI_STORAGE__UPLOADS_DIR=/data/uploads \
    GHSCI_LINEAGE__FILE_PATH=/data/lineage \
    GHSCI_SERVER__FRONTEND_DIR=/app/web \
    GHSCI_SERVER__SERVE_FRONTEND=true

# Why each of those matters, since none is guessable from its name:
#   HOME=/data                  DuckDB caches the spatial extension in
#                               $HOME/.duckdb — on the volume, so it is fetched
#                               once per volume rather than once per container.
#   STORAGE__DATA_DIR           the single storage knob; global_db_path,
#                               project_db_dir and cache.dir all derive from it.
#   LINEAGE__FILE_PATH          defaults to the RELATIVE `logs/openlineage`,
#                               which resolves under the read-only /app and
#                               takes the API down at startup. Must be absolute.
#   SERVER__SERVE_FRONTEND      makes a missing SPA a startup failure instead of
#                               a healthy API with no UI — a difference no
#                               health check can otherwise see.

# Created in the image so a fresh NAMED volume inherits ghsci ownership (Docker
# seeds an empty named volume from the image path, permissions included). A bind
# mount does not — see INSTALL.md for the --user note.
RUN install -d -o ghsci -g ghsci /data /data/uploads

USER ghsci
WORKDIR /app
VOLUME ["/data"]
EXPOSE 8000

# Dependency-free liveness probe — no DB, no threadpool — so it answers whenever
# the event loop can schedule it. urllib rather than curl, to not ship curl.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"]

# ONE uvicorn worker, deliberately: the API is the sole writer of the global
# database, and the drain barrier's lease count lives in this process's memory.
# 0.0.0.0 is the container's own interface, which Docker's port forwarding
# needs; who can reach it is decided where the port is published (see the top).
CMD ["uvicorn", "ghsci.api:create_app_from_deployment", "--factory", \
     "--host", "0.0.0.0", "--port", "8000"]

# Last, so changing it invalidates no layer above. Without it every run and
# incident row records "unknown" — the one field an incident exists to identify.
ARG GHSCI_CODE_VERSION=docker
ENV GHSCI_CODE_VERSION=${GHSCI_CODE_VERSION}
