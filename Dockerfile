ARG BUILD_VERSION=1.9.1
ARG BUILD_REVISION=unknown

ARG BUILD_FROM
FROM $BUILD_FROM AS build

RUN apk add --no-cache nodejs npm

WORKDIR /linky

# Install dependencies (including dev for TypeScript build)
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

# Copy source and build
COPY tsconfig.json ./
COPY src ./src
RUN npm run build

FROM $BUILD_FROM AS deps

RUN apk add --no-cache nodejs npm

WORKDIR /linky

# Install production dependencies only
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts && npm cache clean --force

FROM $BUILD_FROM

ARG BUILD_VERSION
ARG BUILD_REVISION

LABEL org.opencontainers.image.source=https://github.com/bokub/ha-linky
LABEL org.opencontainers.image.title="HA Linky Add-on"
LABEL org.opencontainers.image.description="HA Linky Add-on"
LABEL org.opencontainers.image.licenses=MIT
LABEL org.opencontainers.image.version="${BUILD_VERSION}"
LABEL org.opencontainers.image.revision="${BUILD_REVISION}"

ENV HA_LINKY_VERSION="${BUILD_VERSION}"

RUN apk add --no-cache nodejs

WORKDIR /linky

# Runtime-only files: no devDependencies, no sources
COPY package.json ./
COPY --from=deps /linky/node_modules ./node_modules
COPY --from=build /linky/dist ./dist
COPY run.sh ./run.sh
RUN chmod a+x ./run.sh

CMD [ "./run.sh" ]
