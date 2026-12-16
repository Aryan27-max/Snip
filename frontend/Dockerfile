# The Snip web app (Next.js). Built once with the API's address inside the compose network baked into its
# /api rewrite (next.config.ts reads API_URL at build time), then served with `next start`.
FROM node:24-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG API_URL=http://api:8000
ENV API_URL=$API_URL
RUN npm run build && npm prune --omit=dev

FROM node:24-alpine
WORKDIR /app
ARG API_URL=http://api:8000
# next start reads next.config.ts again, so the address is needed here too, not only for the build.
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 API_URL=$API_URL
COPY --from=build --chown=node:node /app/package.json /app/next.config.ts ./
COPY --from=build --chown=node:node /app/node_modules ./node_modules
COPY --from=build --chown=node:node /app/.next ./.next
COPY --from=build --chown=node:node /app/public ./public
USER node
EXPOSE 3000
CMD ["node_modules/.bin/next", "start", "-H", "0.0.0.0", "-p", "3000"]
