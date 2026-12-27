# syntax=docker/dockerfile:1
#
# virtual-path-sim as an HTTP service, built from source at a pinned commit.
#
# This Dockerfile lives in the NEW repo (virtual-path-ai-fab). The upstream
# repository https://github.com/Virtual-Path/virtual-path-sim is cloned
# read-only at build time and is NOT modified; reuse happens exclusively
# through its HTTP API (/api/v1/...).
#
# Build context: repository root (see docker-compose.yml).

ARG SIM_REPO=https://github.com/Virtual-Path/virtual-path-sim.git
ARG SIM_COMMIT=1c2e14f03195c6396179e81326d4c51d18e6a774
ARG SIM_VERSION=0.1.0-SNAPSHOT

# ---------------------------------------------------------------------------
# Stage 1: build the Spring Boot jar with Maven (Java 17)
# ---------------------------------------------------------------------------
FROM maven:3.9-eclipse-temurin-17 AS build

ARG SIM_REPO
ARG SIM_COMMIT
ARG SIM_VERSION

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src

# Clone and detach at the pinned commit; fail the build if the checkout does
# not resolve to exactly SIM_COMMIT.
RUN git clone "${SIM_REPO}" repo \
 && cd repo \
 && git checkout --detach "${SIM_COMMIT}" \
 && test "$(git rev-parse HEAD)" = "${SIM_COMMIT}" \
 && mvn -B -q -DskipTests package \
 && cp "target/virtual-path-sim-${SIM_VERSION}.jar" /src/sim.jar

# ---------------------------------------------------------------------------
# Stage 2: runtime (JRE 17 only, no Maven, no sources)
# ---------------------------------------------------------------------------
FROM eclipse-temurin:17-jre

WORKDIR /app

COPY --from=build /src/sim.jar /app/sim.jar

# Port and persistent data directories understood by virtual-path-sim.
ENV SIM_PORT=8090 \
    SIM_SCENARIO_DIR=/data/scenarios \
    SIM_RUN_DIR=/data/runs \
    SIM_SNAPSHOT_DIR=/data/snapshots

VOLUME ["/data"]
EXPOSE 8090

ENTRYPOINT ["java", "-jar", "/app/sim.jar"]
