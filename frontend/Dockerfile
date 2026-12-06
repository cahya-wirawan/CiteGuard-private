# Built with the repository root as the context (TDD §11.2):
#   docker build -f frontend/Dockerfile .
FROM node:22-alpine AS builder
# vite.config.ts reads ../VERSION, so the file sits next to the frontend directory.
WORKDIR /build
COPY VERSION ./
WORKDIR /build/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
# corepack installs the pnpm version pinned in package.json ("packageManager").
RUN corepack enable && pnpm install --frozen-lockfile
COPY frontend/ ./
# The benchmark dashboard (W4-07) summarises the committed results files at build time.
COPY benchmarks/results/ /build/benchmarks/results/
RUN pnpm build

# The unprivileged variant runs nginx as a non-root user, so it listens on 8080.
FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
# nginx.conf is a template: the image's entrypoint puts the container's DNS
# servers from /etc/resolv.conf into NGINX_LOCAL_RESOLVERS (127.0.0.11 under
# Docker, the network's DNS server under Podman) and renders it over the
# image's default.conf, which belongs to the nginx user.
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY frontend/nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=builder /build/frontend/dist /usr/share/nginx/html
EXPOSE 8080
