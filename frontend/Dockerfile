# Stage 1: Build static React/Vite bundle
FROM node:22-alpine AS builder

WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
# Default to same-origin /api/v1 proxied through Nginx (override with --build-arg if deploying separately)
ARG VITE_API_BASE_URL=/api/v1
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
ARG VITE_ASYNC_JOBS=false
ENV VITE_ASYNC_JOBS=${VITE_ASYNC_JOBS}
RUN npm run build

# Stage 2: Serve production SPA via Nginx
FROM nginx:1.27-alpine

COPY frontend/nginx.conf.template /etc/nginx/templates/default.conf.template
ENV BACKEND_UPSTREAM=http://backend:8000 NGINX_ENVSUBST_FILTER=^BACKEND_UPSTREAM$
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1/healthz || exit 1
