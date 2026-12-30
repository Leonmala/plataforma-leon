#!/usr/bin/env bash
# Deploy do ENVIO com aprovação pelo JID (broker + verificador [+ mensageiro]). Rode NO HOST, como root, a partir do
# clone do repositório, DEPOIS do deploy/wa-mvp.sh (que grava DONO_NUMERO no plataforma-infra/.env):
#
#   cd /caminho/do/clone && git pull && bash plataforma-infra/deploy/envio.sh [--chip]
#
# O que faz (idempotente; rodar de novo reaplica tudo e recria broker e verificador):
#   1 confere docker/compose e o .env     2 acerta volumes e a rede net-aprov   3 gera os 4 tokens internos
#   4 copia a política do mkt-powerdente  5 sobe o broker (recreate)            6 sobe o verificador
#   7 (só com --chip) sobe o mensageiro    8 resumo (docker compose ps)
#
# Tokens (arquivos 0600 nos volumes, dono certo; nunca na tela, em variável do host ou em arquivo do host):
#   T_INTERNO     broker/interno-token        = verificador/broker-token     (verificador -> /interno do broker)
#   T_BROKER_MSG  broker/mensageiro-token     = mensageiro/broker-token      (broker -> /enviar do mensageiro)
#   T_POSTAR      verificador/postar-token    = mensageiro/postar-token      (verificador -> /postar)
#   T_EVENTOS     mensageiro/eventos-token    = verificador/eventos-token    (mensageiro -> /eventos do verificador)
# Os 4 são gerados num container descartável (sem rede) que enxerga os 3 volumes: o valor nunca sai dele.
# Já existindo os 8 arquivos, são MANTIDOS; ROTACIONAR_TOKENS=1 gera todos de novo.
#
# O verificador precisa de GRUPO_APROVACOES, LEON_LID e CHIP_JIDS no .env (além do DONO_NUMERO, que é o número do
# Leon). Sem eles só o broker sobe e o script avisa que o verificador aguarda o chip. O mensageiro tem
# `profiles: [chip]` e só sobe com --chip (precisa de GRUPO_APROVACOES e CHIP_NUMERO; 1º pareamento: veja os logs).
set -euo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA="$(cd "$AQUI/.." && pwd)"
COMPOSE="$INFRA/compose.yaml"
ENV_ARQ="$INFRA/.env"
POLITICA="$AQUI/politicas/mkt-powerdente.yaml"
PROJETO="plataforma"
VOL_BROKER="${PROJETO}_broker-dados"
VOL_VERIFICADOR="${PROJETO}_verificador-dados"
VOL_MENSAGEIRO="${PROJETO}_mensageiro-sessao"
REDE_APROV="${PROJETO}_net-aprov"
SUBREDE_APROV="10.231.12.0/24"
# shellcheck disable=SC2034 # usado por ips-fixos.sh (carregado logo abaixo)
HERMES="${HERMES_CONTAINER:-hermes-agent}" # Hermes da Marina: o liberar_ips_fixos pode desconectá-lo da net-mcp
ROTACIONAR_TOKENS="${ROTACIONAR_TOKENS:-0}"
COM_CHIP=0
IMAGEM_AUX=""

passo() { printf '\n[%s] %s\n' "$1" "$2"; }
info() { printf '    %s\n' "$1"; }
erro() {
  printf 'ERRO: %s\n' "$1" >&2
  exit 1
}

DC=(docker compose -p "$PROJETO" --project-directory "$INFRA" -f "$COMPOSE")
dc() { "${DC[@]}" "$@"; }
source "$AQUI/ips-fixos.sh"

# Container descartável (imagem do compose, já fixada por digest) como root, sem rede, só com as capabilities de
# chown/gravar: os serviços têm cap_drop ALL e não conseguem acertar o dono do próprio volume. Stdin vai para o script.
aux() {
  local volume="$1" script="$2"
  docker run --rm -i --network none --read-only --user 0:0 --cap-drop ALL \
    --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --security-opt no-new-privileges:true \
    --entrypoint sh -v "$volume:/d" "$IMAGEM_AUX" -c "$script"
}

garantir_volume() {
  if ! docker volume inspect "$1" >/dev/null 2>&1; then
    info "volume $1 não existia: criando (com os rótulos do compose)"
    docker volume create --label "com.docker.compose.project=$PROJETO" \
      --label "com.docker.compose.volume=${1#"${PROJETO}"_}" "$1" >/dev/null
  fi
}

# valor de CHAVE=valor no .env local (última ocorrência; sem aspas/CR). Vazio se ausente.
valor_env() {
  local v=""
  if [ -f "$ENV_ARQ" ]; then v="$(grep -E "^$1=" "$ENV_ARQ" | tail -n 1 | cut -d= -f2- || true)"; fi
  v="${v%$'\r'}"
  v="${v#\"}"
  v="${v%\"}"
  printf '%s' "$v"
}

# ---------------------------------------------------------------------------------------------------------------
verificar_ambiente() {
  passo 1 "Conferindo docker, compose e o .env"
  [ "$(id -u)" = "0" ] || erro "rode como root (sudo bash ...)."
  command -v docker >/dev/null 2>&1 || erro "docker não encontrado no PATH."
  local versao
  versao="$(docker compose version --short 2>/dev/null || true)"
  versao="${versao#v}"
  [[ "$versao" =~ ^([0-9]+)\.([0-9]+) ]] || erro "docker compose indisponível."
  if [ "${BASH_REMATCH[1]}" -lt 2 ] || { [ "${BASH_REMATCH[1]}" -eq 2 ] && [ "${BASH_REMATCH[2]}" -lt 20 ]; }; then
    erro "docker compose $versao é antigo; precisa de 2.20 ou mais."
  fi
  [ -f "$COMPOSE" ] || erro "não achei $COMPOSE (rode a partir do clone do repositório)."
  [ -f "$POLITICA" ] || erro "não achei a política $POLITICA."
  IMAGEM_AUX="$(grep -oE 'curlimages/curl:[^"[:space:]]+@sha256:[0-9a-f]{64}' "$COMPOSE" | head -n 1 || true)"
  [ -n "$IMAGEM_AUX" ] || erro "não achei a imagem auxiliar fixada no compose.yaml."
  if command -v git >/dev/null 2>&1 && ! git -C "$INFRA" check-ignore -q .env; then
    erro "plataforma-infra/.env não está no .gitignore; recuso-me a usá-lo."
  fi
  [ -n "$(valor_env DONO_NUMERO)" ] || erro "DONO_NUMERO ausente no plataforma-infra/.env: rode antes o deploy/wa-mvp.sh."
  info "ok (compose $versao)"
}

preparar_volumes_e_rede() {
  passo 2 "Acertando volumes e a rede net-aprov"
  garantir_volume "$VOL_BROKER"
  garantir_volume "$VOL_VERIFICADOR"
  garantir_volume "$VOL_MENSAGEIRO"
  # A net-aprov da fase 0 não tinha sub-rede fixa (só os placeholders usavam): derruba SÓ eles e a rede velha,
  # sem tocar nos demais serviços; o `up` recria a rede com os IPs fixos.
  local sub
  sub="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$REDE_APROV" 2>/dev/null || true)"
  if [ -n "$sub" ] && [[ "$sub" != *"$SUBREDE_APROV"* ]]; then
    info "net-aprov antiga (sem a sub-rede $SUBREDE_APROV): removendo verificador/mensageiro e a rede"
    dc rm -sf verificador mensageiro >/dev/null || erro "não consegui remover os serviços antigos da net-aprov."
    docker network rm "$REDE_APROV" >/dev/null || erro "não consegui remover a rede antiga $REDE_APROV."
  fi
  info "volumes prontos; net-aprov $SUBREDE_APROV"
}

# Roda DENTRO do container descartável; /dest-* são os volumes. Só imprime "mantidos" ou "gerados".
SCRIPT_TOKENS='set -e; umask 077
chown -R 10001:10001 /dest-broker; chown -R 10002:10002 /dest-verif; chown -R 10005:10005 /dest-msg
novo() { head -c 48 /dev/urandom | base64 | tr "/+" "-_" | tr -d "=\n "; }
par() {
  t="$(novo)"
  printf "%s" "$t" | grep -qE "^[A-Za-z0-9_-]{32,}$" || exit 3
  for d in "$@"; do
    uid="${d%%:*}"; f="${d#*:}"
    printf "%s\n" "$t" > "$f.tmp"
    chown "$uid:$uid" "$f.tmp"; chmod 0600 "$f.tmp"; mv "$f.tmp" "$f"
  done
}
completo=1
for f in /dest-broker/interno-token /dest-broker/mensageiro-token /dest-verif/broker-token \
  /dest-verif/postar-token /dest-verif/eventos-token /dest-msg/broker-token /dest-msg/postar-token \
  /dest-msg/eventos-token; do [ -s "$f" ] || completo=0; done
if [ "$ROTAR" != 1 ] && [ "$completo" = 1 ]; then echo mantidos; exit 0; fi
par 10001:/dest-broker/interno-token 10002:/dest-verif/broker-token
par 10001:/dest-broker/mensageiro-token 10005:/dest-msg/broker-token
par 10002:/dest-verif/postar-token 10005:/dest-msg/postar-token
par 10005:/dest-msg/eventos-token 10002:/dest-verif/eventos-token
echo gerados'

gerar_tokens() {
  passo 3 "Gerando os 4 tokens internos direto nos volumes (0600; não exibidos)"
  local resultado
  resultado="$(docker run --rm -i --network none --read-only --user 0:0 --cap-drop ALL \
    --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --security-opt no-new-privileges:true \
    --entrypoint sh -v "$VOL_BROKER:/dest-broker" -v "$VOL_VERIFICADOR:/dest-verif" \
    -v "$VOL_MENSAGEIRO:/dest-msg" "$IMAGEM_AUX" -c "ROTAR=$ROTACIONAR_TOKENS; $SCRIPT_TOKENS" </dev/null)" ||
    erro "não consegui gerar/gravar os tokens (nada foi mostrado na tela)."
  case "$resultado" in
    gerados) info "4 tokens gerados (broker, verificador e mensageiro; dono e modo conferidos)" ;;
    mantidos) info "tokens já existiam: mantidos (ROTACIONAR_TOKENS=1 para gerar de novo)" ;;
    *) erro "resposta inesperada do container de tokens." ;;
  esac
}

copiar_politica() {
  passo 4 "Copiando a política do mkt-powerdente para o broker"
  aux "$VOL_BROKER" 'mkdir -p /d/politicas && cat > /d/politicas/mkt-powerdente.yaml &&
    chown -R 10001:10001 /d/politicas && chmod 0750 /d/politicas && chmod 0640 /d/politicas/mkt-powerdente.yaml' \
    <"$POLITICA" || erro "não consegui gravar a política no volume do broker."
  info "/dados/politicas/mkt-powerdente.yaml"
}

subir_broker() {
  passo 5 "Recriando o broker (política e tokens são lidos só na partida)"
  liberar_ips_fixos
  ja_subiu broker
  ja_subiu verificador # sobe no passo 6, só com as chaves do chip
  if ! dc up -d --build --force-recreate --wait --wait-timeout 180 broker; then
    dc logs --no-color --tail 40 broker || true
    devolver_liberados
    erro "o broker não ficou saudável (últimas linhas do log acima)."
  fi
  # o arquivador (e outros que o liberar_ips_fixos tirou do IP fixo) volta; o Hermes volta ao IP 10.231.10.10
  devolver_liberados
  info "broker saudável (/interno só na net-aprov)"
}

subir_verificador() {
  passo 6 "Subindo o verificador"
  ja_subiu verificador
  local faltam=()
  for chave in GRUPO_APROVACOES LEON_LID CHIP_JIDS; do
    [ -n "$(valor_env "$chave")" ] || faltam+=("$chave")
  done
  if [ "${#faltam[@]}" -gt 0 ]; then
    info "verificador aguardando o chip (GRUPO_APROVACOES/CHIP_JIDS): faltam no .env: ${faltam[*]}"
    info "enquanto isso o broker segue sem /interno aprovando nada: pedidos ficam pendentes e expiram em 24 h."
    return 0
  fi
  if ! dc up -d --build --force-recreate --wait --wait-timeout 120 verificador; then
    dc logs --no-color --tail 40 verificador || true
    erro "o verificador não ficou saudável (últimas linhas do log acima)."
  fi
  info "verificador saudável"
}

subir_mensageiro() {
  [ "$COM_CHIP" -eq 1 ] || {
    info "mensageiro não sobe sem chip. Quando houver: bash plataforma-infra/deploy/envio.sh --chip"
    return 0
  }
  passo 7 "Subindo o mensageiro (profile chip)"
  [ -n "$(valor_env GRUPO_APROVACOES)" ] || erro "GRUPO_APROVACOES ausente no .env: o mensageiro não sobe sem ele."
  [ -n "$(valor_env CHIP_NUMERO)" ] || erro "CHIP_NUMERO ausente no .env (número do chip, só dígitos, com DDI)."
  if ! dc --profile chip up -d --build --force-recreate --wait --wait-timeout 120 mensageiro; then
    dc --profile chip logs --no-color --tail 40 mensageiro || true
    erro "o mensageiro não ficou saudável (últimas linhas do log acima)."
  fi
  info "mensageiro de pé: o código de pareamento sai nos logs (docker compose --profile chip logs mensageiro)"
}

resumo() {
  passo 8 "Resumo"
  dc --profile chip ps || true
  info "e-mail aprovado só envia depois de autorizar o escopo de envio do Google e reiniciar o broker."
}

main() {
  case "${1:-}" in
    "") ;;
    --chip) COM_CHIP=1 ;;
    *)
      echo "uso: bash plataforma-infra/deploy/envio.sh [--chip]" >&2
      exit 2
      ;;
  esac
  [ "$#" -le 1 ] || {
    echo "uso: bash plataforma-infra/deploy/envio.sh [--chip]" >&2
    exit 2
  }
  verificar_ambiente
  preparar_volumes_e_rede
  gerar_tokens
  copiar_politica
  subir_broker
  subir_verificador
  subir_mensageiro
  resumo
}

main "$@"
