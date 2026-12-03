# ─── build ────────────────────────────────────────────────────────────────────
# 20+ for import.meta.resolve, which vite.config.ts uses to pin ONNX Runtime.
FROM node:22-alpine AS build
ARG VITE_API_BASE_URL
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
# Where the browser fetches the Parakeet files for on-device transcription.
# Empty means Hugging Face's own copy; see .env.example.
ARG VITE_PARAKEET_MODEL_BASE
ENV VITE_PARAKEET_MODEL_BASE=${VITE_PARAKEET_MODEL_BASE}
ARG VITE_PARAKEET_ENCODER_DATA=0
ENV VITE_PARAKEET_ENCODER_DATA=${VITE_PARAKEET_ENCODER_DATA}
# Same, for the experimental on-device summariser's Qwen3.5 weights, and for
# ONNX Runtime's own wasm + glue (which transformers.js otherwise fetches
# from jsdelivr at runtime). Empty is the working default for both.
ARG VITE_SUMMARY_MODEL_BASE
ENV VITE_SUMMARY_MODEL_BASE=${VITE_SUMMARY_MODEL_BASE}
ARG VITE_ORT_WASM_BASE
ENV VITE_ORT_WASM_BASE=${VITE_ORT_WASM_BASE}
# Mainland ICP filing number shown in the footer. Empty renders nothing.
ARG VITE_ICP_BEIAN
ENV VITE_ICP_BEIAN=${VITE_ICP_BEIAN}

WORKDIR /web
COPY package.json package-lock.json ./
# The browser bundle uses onnxruntime-web.
RUN ONNXRUNTIME_NODE_INSTALL=skip npm ci
COPY . .
RUN npm run build

# ─── runtime ──────────────────────────────────────────────────────────────────
FROM nginx:stable-alpine
ENV MS_GATEWAY_MAX_BODY_BYTES=2149580800
ENV MS_GATEWAY_TIMEOUT_SECONDS=600
ENV MS_GATEWAY_SCHEME=http
ENV MS_GATEWAY_TRUSTED_PROXY=127.0.0.1
ENV MS_GATEWAY_REQUEST_RATE=20r/s
ENV NGINX_ENVSUBST_FILTER=^MS_GATEWAY_
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY nginx-api.inc /etc/nginx/snippets/mediascribe-api.inc
COPY --from=build /web/dist /usr/share/nginx/html

