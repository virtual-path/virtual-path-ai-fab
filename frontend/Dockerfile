# syntax=docker/dockerfile:1
#
# Virtual Path AI-Fab frontend - React 19 + TypeScript + Vite + Three.js,
# served by nginx (which also reverse-proxies /api/ and /files/ to backend).
# Build context: ./frontend
#
# NOTE: authored in an environment without a running Docker daemon; not built
# or executed there. Verify with `docker compose up --build` before relying on it.
# `npm ci` requires frontend/package-lock.json to be present in the build context.

# ---------------------------------------------------------------------------
# Stage 1: build the static bundle
# ---------------------------------------------------------------------------
FROM node:22-alpine AS build

WORKDIR /app

COPY package*.json ./
RUN npm ci

COPY . .
RUN npm run build

# ---------------------------------------------------------------------------
# Stage 2: serve with nginx and proxy the API + generated files
# ---------------------------------------------------------------------------
FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
