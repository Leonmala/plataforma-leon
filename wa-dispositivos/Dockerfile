# Arquivador do WhatsApp (Baileys, só leitura). Spec: fase-2-3-mvp-wa.md, seção 5.
# Build no host (`docker compose build arquivador`, com internet para o npm); o container sai só pelo egress-proxy.
# Imagem base fixada por tag + digest (mesma versão do Node do CI). Contexto de build: esta pasta.
ARG NODE_IMAGE=node:20.20.2-slim@sha256:2cf067cfed83d5ea958367df9f966191a942351a2df77d6f0193e162b5febfc0

# --- compila o TypeScript (dependências de desenvolvimento só existem aqui)
FROM ${NODE_IMAGE} AS build
WORKDIR /app
COPY package.json package-lock.json tsconfig*.json ./
RUN npm ci --no-audit --no-fund
COPY src ./src
RUN npm run build

# --- dependências de produção
FROM ${NODE_IMAGE} AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund \
    && npm cache clean --force

# --- imagem final: node_modules de produção + dist/, sem npm cache e sem fontes
FROM ${NODE_IMAGE}
# UID 10003 = o `user:` do compose. O /dados nasce com esse dono (volumes novos herdam; os antigos o deploy corrige).
RUN groupadd --gid 10003 arquivador \
    && useradd --uid 10003 --gid 10003 --no-create-home --shell /usr/sbin/nologin arquivador \
    && mkdir /dados \
    && chown 10003:10003 /dados
ENV NODE_ENV=production \
    HOME=/tmp
WORKDIR /app
COPY package.json ./
COPY --from=deps /app/node_modules ./node_modules
COPY --from=build /app/dist ./dist
# o COPY herda o modo dos arquivos do clone do host (umask 077 -> 0600, ilegível pelo uid do serviço): normaliza aqui
RUN chmod -R a+rX,go-w /app
USER 10003:10003
CMD ["node", "dist/arquivador/main.js"]
