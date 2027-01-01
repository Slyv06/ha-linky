ARG BUILD_VERSION=1.9.1
ARG BUILD_REVISION=unknown

FROM alpine:3.24 AS build

RUN apk add --no-cache nodejs npm

WORKDIR /linky

# Install dependencies (including dev for TypeScript build)
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

# Copy source and build
COPY tsconfig.json ./
COPY src ./src
RUN npm run build

FROM alpine:3.24 AS deps

RUN apk add --no-cache nodejs npm

WORKDIR /linky

# Install production dependencies only
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts && npm cache clean --force

FROM alpine:3.24

ARG BUILD_VERSION
ARG BUILD_REVISION

LABEL org.opencontainers.image.source=https://github.com/bokub/ha-linky
LABEL org.opencontainers.image.title="HA Linky Standalone"
LABEL org.opencontainers.image.description="HA Linky Standalone"
LABEL org.opencontainers.image.licenses=MIT
LABEL org.opencontainers.image.version="${BUILD_VERSION}"
LABEL org.opencontainers.image.revision="${BUILD_REVISION}"

ENV HA_LINKY_VERSION="${BUILD_VERSION}"

RUN apk add --no-cache nodejs \
  && addgroup -S linky && adduser -S linky -G linky

WORKDIR /linky

# Runtime-only files: no npm, no devDependencies, no sources
COPY package.json ./
COPY --from=deps /linky/node_modules ./node_modules
COPY --from=build /linky/dist ./dist

USER linky

CMD [ "node", "--experimental-modules", "dist/index.js" ]
