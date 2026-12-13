# syntax=docker/dockerfile:1
# TODO: バージョンチェック
FROM node:26-alpine AS builder
WORKDIR /app

COPY package.json package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY . .
ENV NODE_OPTIONS="--max-old-space-size=512"
RUN npm run build

FROM nginx:1.31-alpine-slim
RUN rm -rf /usr/share/nginx/html/*

COPY nginx.conf /etc/nginx/nginx.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
