#!/usr/bin/env bash
# Deploy da CASA dos agentes (hermes-operadores + casa-gestor). Rode NO HOST, como root, a partir do clone do
# repositório, DEPOIS do deploy/wa-mvp.sh e do deploy/envio.sh (o broker precisa dos tokens internos do envio):
#
#   cd /caminho/do/clone && git pull && \
#   bash plataforma-infra/deploy/casa.sh --chave-llm ARQ [--telegram AGENTE=ARQ]... [--leon-telegram-id ARQ]
#
# O que faz (idempotente; rodar de novo mantém tokens e segredos e recria broker e gestor):
#   1 confere docker/compose, o Hermes da Marina e os arquivos de segredo    2 acerta volumes (dono certo)
#   3 gera os tokens admin e status (0600)    4 copia os segredos para o volume do gestor
#   5 sobe o broker (recreate)    6 sobe o casa-gestor (recreate)    7 sobe o hermes-operadores
#   8 grava o token de status no perfil marina (CLI do Hermes) e liga o Hermes à net-mcp
#   9 espera o 1º status do gestor    10 imprime só `docker compose ps` e o status (campos fixos).
#
# Tokens (arquivos 0600, dono certo; nascem dentro de um container descartável sem rede e NUNCA vão à tela, a
# variável do host ou a arquivo do host):
#   admin    broker: admin-token  = casa-gestor: segredos/admin-token  (gestor -> /admin do broker, net-casa)
#   status   casa-gestor: segredos/status-token                         (Marina -> GET /status, net-mcp)
# O token de status também vai ao .env do perfil marina por `hermes config set CASA_STATUS_TOKEN`, lido do stdin
# (o valor passa por pipe; não fica em argumento do script nem em variável). Já existindo, os tokens são MANTIDOS;
# ROTACIONAR_TOKENS=1 gera de novo.
#
# Segredos (arquivos de origem LIDOS e APAGADOS depois da cópia; vão para segredos/ do volume do gestor, 0600):
#   --chave-llm ARQ            segredos/chave-llm            (a mesma chave do LLM da Marina; obrigatória na 1ª vez)
#   --telegram AGENTE=ARQ      segredos/AGENTE/telegram-token (repetível: um bot por agente, criado no @BotFather)
#   --leon-telegram-id ARQ     segredos/leon-telegram-id     (id numérico do Leon: único dono dos bots)
# Sem --telegram o agente fica só na fumaça (status: telegram_sem_token); sem o id do Leon a plataforma telegram
# não liga (status: telegram_sem_dono).
set -euo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA="$(cd "$AQUI/.." && pwd)"
COMPOSE="$INFRA/compose.yaml"
PROJETO="plataforma"
VOL_BROKER="${PROJETO}_broker-dados"
VOL_GESTOR="${PROJETO}_casa-gestor"
VOL_CASA="${PROJETO}_casa-hermes"
REDE_MCP="${PROJETO}_net-mcp"
HERMES="${HERMES_CONTAINER:-hermes-agent}" # nome real do container do Hermes da Marina
ROTACIONAR_TOKENS="${ROTACIONAR_TOKENS:-0}"
ESPERA_STATUS="${CASA_ESPERA_STATUS_S:-240}"
INTERVALO_STATUS="${CASA_INTERVALO_STATUS_S:-3}"
IMAGEM_AUX=""
ARQ_LLM=""
ARQ_DONO=""
AGENTES_TG=() # nomes dos agentes com --telegram
ARQS_TG=()    # arquivos de origem, na mesma ordem
STATUS_JSON=""
RESERVADOS=" chave-llm leon-telegram-id tokens "

passo() { printf '\n[%s] %s\n' "$1" "$2"; }
info() { printf '    %s\n' "$1"; }
erro() {
  printf 'ERRO: %s\n' "$1" >&2
  exit 1
}
uso() {
  echo "uso: bash plataforma-infra/deploy/casa.sh [--chave-llm ARQ] [--telegram AGENTE=ARQ]... [--leon-telegram-id ARQ]" >&2
  exit 2
}

DC=(docker compose -p "$PROJETO" --project-directory "$INFRA" -f "$COMPOSE")
dc() { "${DC[@]}" "$@"; }

# shellcheck source=redes.sh
source "$AQUI/redes.sh"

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

# ---------------------------------------------------------------------------------------------------------------
# Argumentos: só valida forma (nunca imprime o conteúdo de nenhum arquivo de segredo).
arquivo_ok() { # <arquivo> <regex do conteúdo>: arquivo comum (não link), uma única linha não vazia no formato
  local f="$1" formato="$2"
  [ -f "$f" ] && [ ! -L "$f" ] && [ -r "$f" ] || return 1
  [ "$(grep -c . "$f" || true)" = "1" ] || return 1
  grep -qE "$formato" "$f"
}

FORMATO_LLM='^[[:space:]]*[^[:space:]]{16,512}[[:space:]]*$'
FORMATO_BOT='^[[:space:]]*[0-9]{5,15}:[A-Za-z0-9_-]{30,80}[[:space:]]*$'
FORMATO_DONO='^[[:space:]]*[0-9]{5,15}[[:space:]]*$'

ler_argumentos() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --chave-llm)
        [ "$#" -ge 2 ] && [ -z "$ARQ_LLM" ] || uso
        ARQ_LLM="$2"
        shift 2
        ;;
      --leon-telegram-id)
        [ "$#" -ge 2 ] && [ -z "$ARQ_DONO" ] || uso
        ARQ_DONO="$2"
        shift 2
        ;;
      --telegram)
        [ "$#" -ge 2 ] || uso
        [[ "$2" =~ ^([a-z][a-z0-9-]{2,30})=(.+)$ ]] || uso
        local nome="${BASH_REMATCH[1]}" arq="${BASH_REMATCH[2]}" ja
        [[ "$RESERVADOS" != *" $nome "* ]] || erro "nome de agente reservado: $nome."
        for ja in "${AGENTES_TG[@]+"${AGENTES_TG[@]}"}"; do
          [ "$ja" != "$nome" ] || erro "--telegram repetido para o agente $nome."
        done
        AGENTES_TG+=("$nome")
        ARQS_TG+=("$arq")
        shift 2
        ;;
      *) uso ;;
    esac
  done
  if [ -n "$ARQ_LLM" ]; then
    arquivo_ok "$ARQ_LLM" "$FORMATO_LLM" || erro "--chave-llm: arquivo ausente, ilegível ou fora do formato (uma linha, sem espaços)."
  fi
  if [ -n "$ARQ_DONO" ]; then
    arquivo_ok "$ARQ_DONO" "$FORMATO_DONO" || erro "--leon-telegram-id: arquivo ausente, ilegível ou fora do formato (só dígitos)."
  fi
  local i
  for i in "${!AGENTES_TG[@]}"; do
    arquivo_ok "${ARQS_TG[$i]}" "$FORMATO_BOT" ||
      erro "--telegram ${AGENTES_TG[$i]}: arquivo ausente, ilegível ou fora do formato (NNNN:token do @BotFather)."
  done
}

# ---------------------------------------------------------------------------------------------------------------
verificar_ambiente() {
  passo 1 "Conferindo docker, compose, o Hermes da Marina e os segredos"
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
  IMAGEM_AUX="$(grep -oE 'curlimages/curl:[^"[:space:]]+@sha256:[0-9a-f]{64}' "$COMPOSE" | head -n 1 || true)"
  [ -n "$IMAGEM_AUX" ] || erro "não achei a imagem auxiliar fixada no compose.yaml."
  local estado
  estado="$(docker inspect -f '{{.State.Running}}' "$HERMES" 2>/dev/null || true)"
  [ -n "$estado" ] || erro "container '$HERMES' não existe. Suba o Hermes antes e rode de novo."
  [ "$estado" = "true" ] || erro "container '$HERMES' existe mas não está rodando. Inicie-o e rode de novo."
  info "ok (compose $versao)"
}

preparar_volumes() {
  passo 2 "Acertando os volumes (dono 10001 no broker, 10006 na casa)"
  garantir_volume "$VOL_BROKER"
  garantir_volume "$VOL_GESTOR"
  garantir_volume "$VOL_CASA"
  # a casa e o gestor rodam com cap_drop ALL como uid 10006: o dono do volume precisa estar certo antes
  aux "$VOL_CASA" 'chown 10006:10006 /d && chmod 0700 /d' </dev/null ||
    erro "não consegui acertar o dono do volume da casa."
  aux "$VOL_GESTOR" 'mkdir -p /d/segredos && chown 10006:10006 /d /d/segredos && chmod 0700 /d /d/segredos' </dev/null ||
    erro "não consegui acertar o dono do volume do gestor."
  info "volumes prontos"
}

# Roda DENTRO do container descartável; /dest-* são os volumes. Só imprime "mantidos" ou "gerados".
SCRIPT_TOKENS='set -e; umask 077
novo() { head -c 48 /dev/urandom | base64 | tr "/+" "-_" | tr -d "=\n "; }
gerar() { # nunca começa com "-": o token vai a `hermes config set` e seria lido como opção
  t="$(novo)"
  while :; do case "$t" in -*) t="$(novo)" ;; *) break ;; esac; done
  printf "%s" "$t" | grep -qE "^[A-Za-z0-9_-]{32,}$" || exit 3
}
grava() { # <uid> <arquivo>
  printf "%s\n" "$t" > "$2.tmp"; chown "$1:$1" "$2.tmp"; chmod 0600 "$2.tmp"; mv "$2.tmp" "$2"
}
resultado=mantidos
if [ "$ROTAR" = 1 ] || [ ! -s /dest-broker/admin-token ] || [ ! -s /dest-gestor/segredos/admin-token ]; then
  gerar; grava 10001 /dest-broker/admin-token; grava 10006 /dest-gestor/segredos/admin-token
  resultado=gerados
fi
if [ "$ROTAR" = 1 ] || [ ! -s /dest-gestor/segredos/status-token ]; then
  gerar; grava 10006 /dest-gestor/segredos/status-token
  resultado=gerados
fi
echo "$resultado"'

gerar_tokens() {
  passo 3 "Gerando os tokens admin e status direto nos volumes (0600; não exibidos)"
  local resultado
  resultado="$(docker run --rm -i --network none --read-only --user 0:0 --cap-drop ALL \
    --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --security-opt no-new-privileges:true \
    --entrypoint sh -v "$VOL_BROKER:/dest-broker" -v "$VOL_GESTOR:/dest-gestor" \
    "$IMAGEM_AUX" -c "ROTAR=$ROTACIONAR_TOKENS; $SCRIPT_TOKENS" </dev/null)" ||
    erro "não consegui gerar/gravar os tokens (nada foi mostrado na tela)."
  case "$resultado" in
    gerados) info "tokens gerados (admin: broker + gestor; status: gestor; dono e modo conferidos)" ;;
    mantidos) info "tokens já existiam: mantidos (ROTACIONAR_TOKENS=1 para gerar de novo)" ;;
    *) erro "resposta inesperada do container de tokens." ;;
  esac
}

# Roda no container descartável; REL é o caminho relativo em segredos/. O segredo entra pelo stdin (nunca por
# argumento) e é gravado por arquivo temporário + rename, com dono 10006 e modo 0600.
SCRIPT_SEGREDO='set -e; umask 077
d=/d/segredos
mkdir -p "$d"
case "$REL" in */*) mkdir -p "$d/${REL%/*}"; chown 10006:10006 "$d/${REL%/*}"; chmod 0700 "$d/${REL%/*}" ;; esac
cat > "$d/$REL.tmp"
[ -s "$d/$REL.tmp" ] || { rm -f "$d/$REL.tmp"; exit 4; }
chown 10006:10006 "$d/$REL.tmp"; chmod 0600 "$d/$REL.tmp"; mv "$d/$REL.tmp" "$d/$REL"'

# Copia um arquivo de origem para segredos/<rel>: tira os espaços e põe um \n; o valor só passa por pipe.
copiar_segredo() { # <rel> <arquivo-origem>
  local rel="$1" origem="$2"
  { tr -d '[:space:]' <"$origem" && echo; } | aux "$VOL_GESTOR" "REL=$rel; $SCRIPT_SEGREDO" ||
    erro "não consegui gravar segredos/$rel no volume do gestor."
  info "segredos/$rel gravado (0600; não exibido)"
}

copiar_segredos() {
  passo 4 "Copiando os segredos para o volume do gestor (0600; não exibidos)"
  local i
  if [ -n "$ARQ_LLM" ]; then
    copiar_segredo chave-llm "$ARQ_LLM"
  elif aux "$VOL_GESTOR" 'test -s /d/segredos/chave-llm' </dev/null; then
    info "chave-llm já estava no volume: mantida"
  else
    erro "falta --chave-llm ARQ (a chave do LLM da Marina): o volume do gestor ainda não tem segredos/chave-llm."
  fi
  for i in "${!AGENTES_TG[@]}"; do
    copiar_segredo "${AGENTES_TG[$i]}/telegram-token" "${ARQS_TG[$i]}"
  done
  if [ -n "$ARQ_DONO" ]; then
    copiar_segredo leon-telegram-id "$ARQ_DONO"
  fi
  [ "${#AGENTES_TG[@]}" -gt 0 ] || [ -n "$ARQ_DONO" ] || info "sem --telegram/--leon-telegram-id: o que já estava no volume continua valendo"
  apagar_origens
}

# Só depois de TODAS as cópias darem certo: os arquivos de origem somem do host.
apagar_origens() {
  local f falhou=0
  for f in "$ARQ_LLM" "$ARQ_DONO" "${ARQS_TG[@]+"${ARQS_TG[@]}"}"; do
    [ -n "$f" ] || continue
    rm -f -- "$f" || falhou=1
    [ ! -e "$f" ] || falhou=1
  done
  [ "$falhou" -eq 0 ] || erro "os segredos foram copiados, mas não consegui apagar um arquivo de origem: apague-o à mão."
  info "arquivos de origem apagados"
}

subir_broker() {
  passo 5 "Recriando o broker (tokens e políticas são lidos só na partida; /admin na net-casa)"
  reconciliar_redes
  if ! dc up -d --build --force-recreate --wait --wait-timeout 180 broker; then
    dc logs --no-color --tail 40 broker || true
    religar_apos_redes
    erro "o broker não ficou saudável (últimas linhas do log acima)."
  fi
  info "broker saudável"
  religar_apos_redes
}

subir_gestor() {
  passo 6 "Recriando o casa-gestor"
  if ! dc up -d --build --force-recreate --wait --wait-timeout 180 casa-gestor; then
    dc logs --no-color --tail 40 casa-gestor || true
    erro "o casa-gestor não ficou saudável (últimas linhas do log acima)."
  fi
  info "casa-gestor saudável (status só na net-mcp)"
}

subir_casa() {
  passo 7 "Subindo o hermes-operadores"
  # sem --wait: o gateway só fica saudável depois do 1º ciclo do gestor (que cria os perfis); o status confere
  if ! dc up -d --build hermes-operadores; then
    dc logs --no-color --tail 40 hermes-operadores || true
    erro "não consegui subir o hermes-operadores (últimas linhas do log acima)."
  fi
  info "hermes-operadores no ar (a saúde dele depende do 1º ciclo do gestor)"
}

# O token de status vai do volume do gestor ao `hermes config set` por pipe: nunca passa por variável nem argumento.
gravar_token_status() {
  passo 8 "Gravando CASA_STATUS_TOKEN no perfil marina do $HERMES e ligando-o à net-mcp"
  local rc=0
  aux "$VOL_GESTOR" 'cat /d/segredos/status-token' </dev/null |
    docker exec -i "$HERMES" sh -c 'IFS= read -r T || exit 4; [ -n "$T" ] || exit 4
case "$T" in -*) exit 5 ;; esac
exec hermes -p marina config set CASA_STATUS_TOKEN "$T"' >/dev/null 2>&1 || rc=$?
  [ "$rc" -eq 0 ] || erro "não consegui gravar o token de status no perfil marina do $HERMES (rc=$rc)."
  info "CASA_STATUS_TOKEN gravado no perfil marina (não exibido)"
  local redes saida
  redes="$(docker inspect -f '{{json .NetworkSettings.Networks}}' "$HERMES" 2>/dev/null || true)"
  if [[ "$redes" == *"\"$REDE_MCP\""* ]]; then
    info "$HERMES já estava na net-mcp"
  elif ! saida="$(docker network connect "$REDE_MCP" "$HERMES" 2>&1)"; then
    [[ "$saida" == *"already exists"* ]] || erro "docker network connect falhou: $saida"
    info "$HERMES já estava na net-mcp"
  else
    info "$HERMES conectado à net-mcp"
  fi
}

# O status é consultado DENTRO do gestor (ele lê o próprio token); o valor do token não sai de lá.
esperar_status() {
  passo 9 "Esperando o 1º status do gestor (até ${ESPERA_STATUS}s)"
  local fim=$((SECONDS + ESPERA_STATUS)) saida=""
  while :; do
    if saida="$(dc exec -T casa-gestor python -m casa_agentes status </dev/null 2>/dev/null)" && [[ "$saida" == "{"* ]]; then
      STATUS_JSON="$saida"
      info "status recebido"
      return 0
    fi
    [ "$SECONDS" -lt "$fim" ] || break
    sleep "$INTERVALO_STATUS"
  done
  dc logs --no-color --tail 40 casa-gestor || true
  erro "o gestor não respondeu o /status em ${ESPERA_STATUS}s (últimas linhas do log acima)."
}

resumo() {
  passo 10 "Resumo"
  dc ps || true
  printf '\nstatus: %s\n' "$STATUS_JSON"
}

main() {
  ler_argumentos "$@"
  verificar_ambiente
  preparar_volumes
  gerar_tokens
  copiar_segredos
  subir_broker
  subir_gestor
  subir_casa
  gravar_token_status
  esperar_status
  resumo
}

main "$@"
