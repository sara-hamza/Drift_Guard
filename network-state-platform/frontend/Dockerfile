# --- build stage: compile the TypeScript/React bundle ---
FROM node:22-alpine AS build
WORKDIR /app

# Copy manifests first so dependency installation is cached independently of source.
COPY package.json package-lock.json* ./
RUN npm install

COPY . .
RUN npm run build

# --- runtime stage: nginx serves the static bundle and proxies /api to the backend ---
FROM nginx:1.27-alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
