#!/usr/bin/env bash
# Deploy do MVP do arquivo WhatsApp (broker + arquivador). Rode NO HOST, como root, a partir do clone do repositório:
#
#   cd /caminho/do/clone && git pull && bash plataforma-infra/deploy/wa-mvp.sh <seu_numero_com_ddi>   # ex.: 5511999990000
#
# O que faz (idempotente; rodar de novo reaplica tudo e GIRA os dois tokens, reiniciando broker e arquivador):
#   1 confere docker/compose/hermes-agent   2 grava DONO_NUMERO e PAREAR_NUMERO no .env local (não versionado)
#   3 acerta o dono dos volumes (container descartável)   4 copia a política do mkt-powerdente para o volume do broker
#   5 sobe o broker (build) e espera ficar saudável   6 emite o token de ingest direto para o volume do arquivador
#   7 emite o token do mkt-powerdente direto para o perfil do Hermes   8 conecta o hermes-agent à rede net-mcp
#   9 sobe o arquivador (build) e mostra o código de pareamento   10 resumo (docker compose ps)
#
# Nenhum token passa pela tela, por arquivo do host nem por variável do shell: o broker imprime, um pipe leva direto
# ao destino. RISCO RESIDUAL: no passo 7 o token aparece por instantes na lista de processos DENTRO do hermes-agent
# (argumento do `hermes config set`, que é o único caminho suportado); não aparece no `ps` do host.
# Variáveis opcionais (testes): TEMPO_PAREAMENTO (padrão 180 s p/ achar o código), TEMPO_CONEXAO (padrão 180 s p/
# confirmar a conexão depois do código), INTERVALO_LOG (padrão 2 s).
set -euo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA="$(cd "$AQUI/.." && pwd)"
COMPOSE="$INFRA/compose.yaml"
ENV_ARQ="$INFRA/.env"
POLITICA="$AQUI/politicas/mkt-powerdente.yaml"
PROJETO="plataforma"
VOL_BROKER="${PROJETO}_broker-dados"
VOL_ARQUIVADOR="${PROJETO}_arquivador-sessao"
REDE_MCP="${PROJETO}_net-mcp"
SUBREDE_MCP="10.231.10.0/24"
REDE_INGEST="${PROJETO}_net-ingest"
SUBREDE_INGEST="10.231.11.0/24"
PORTA_MCP="8700"
HERMES="${HERMES_CONTAINER:-hermes-agent}"  # nome real do container do Hermes (ex.: o do compose do WebUI)
AGENTE="mkt-powerdente"
OUTROS_SERVICOS=(egress-proxy midia-worker)  # verificador/mensageiro: deploy/envio.sh; a casa: deploy/casa.sh
TEMPO_PAREAMENTO="${TEMPO_PAREAMENTO:-180}"
TEMPO_CONEXAO="${TEMPO_CONEXAO:-180}"
INTERVALO_LOG="${INTERVALO_LOG:-2}"
LOG_TMP=""
LOG_PID=""
IMAGEM_AUX=""
NUMERO=""

passo() { printf '\n[%s] %s\n' "$1" "$2"; }
info() { printf '    %s\n' "$1"; }
erro() {
  printf 'ERRO: %s\n' "$1" >&2
  exit 1
}

limpar() {
  if [ -n "$LOG_PID" ]; then
    kill "$LOG_PID" 2>/dev/null || true
    wait "$LOG_PID" 2>/dev/null || true
  fi
  [ -z "$LOG_TMP" ] || rm -f "$LOG_TMP"
}
trap limpar EXIT

DC=(docker compose -p "$PROJETO" --project-directory "$INFRA" -f "$COMPOSE")
dc() { "${DC[@]}" "$@"; }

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

atualizar_env() {
  local chave="$1" valor="$2" tmp
  tmp="$(mktemp "$INFRA/.env.XXXXXX")"
  chmod 0600 "$tmp"
  {
    if [ -f "$ENV_ARQ" ]; then grep -v "^${chave}=" "$ENV_ARQ" || true; fi
    printf '%s=%s\n' "$chave" "$valor"
  } >"$tmp"
  mv "$tmp" "$ENV_ARQ"
}

# ---------------------------------------------------------------------------------------------------------------
verificar_ambiente() {
  passo 1 "Conferindo docker, compose e hermes-agent"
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
    erro "plataforma-infra/.env não está no .gitignore; não vou gravar o número ali."
  fi
  local estado
  estado="$(docker inspect -f '{{.State.Running}}' "$HERMES" 2>/dev/null || true)"
  [ -n "$estado" ] || erro "container '$HERMES' não existe. Suba o Hermes antes e rode de novo."
  [ "$estado" = "true" ] || erro "container '$HERMES' existe mas não está rodando. Inicie-o e rode de novo."
  info "ok (compose $versao)"
}

gravar_env() {
  passo 2 "Gravando o número no .env local (não versionado)"
  atualizar_env DONO_NUMERO "$NUMERO"
  atualizar_env PAREAR_NUMERO "$NUMERO"
  info "plataforma-infra/.env atualizado (0600)"
}

acertar_volumes() {
  passo 3 "Acertando o dono dos volumes"
  garantir_volume "$VOL_BROKER"
  garantir_volume "$VOL_ARQUIVADOR"
  aux "$VOL_BROKER" 'chown -R 10001:10001 /d' </dev/null || erro "chown do volume do broker falhou."
  aux "$VOL_ARQUIVADOR" 'chown -R 10003:10003 /d' </dev/null || erro "chown do volume do arquivador falhou."
  info "broker-dados -> 10001, arquivador-sessao -> 10003"
}

copiar_politica() {
  passo 4 "Copiando a política do $AGENTE para o broker"
  aux "$VOL_BROKER" 'mkdir -p /d/politicas && cat > /d/politicas/mkt-powerdente.yaml &&
    chown -R 10001:10001 /d/politicas && chmod 0750 /d/politicas && chmod 0640 /d/politicas/mkt-powerdente.yaml' \
    <"$POLITICA" || erro "não consegui gravar a política no volume do broker."
  info "/dados/politicas/mkt-powerdente.yaml"
}

subir_broker() {
  passo 5 "Subindo o broker (build) e esperando ficar saudável"
  # Redes antigas da fase 0 (sem sub-rede fixa): o compose não as recria enquanto outros containers do projeto as
  # usam, e o broker não sobe com IP fixo nelas. Derruba o projeto (SEM -v: os volumes ficam) e o `up` recria tudo.
  local sub rede esperada antigas=""
  for par in "$REDE_MCP=$SUBREDE_MCP" "$REDE_INGEST=$SUBREDE_INGEST"; do
    rede="${par%%=*}"
    esperada="${par#*=}"
    sub="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$rede" 2>/dev/null || true)"
    if [ -n "$sub" ] && [[ "$sub" != *"$esperada"* ]]; then antigas+=" $rede"; fi
  done
  if [ -n "$antigas" ]; then
    info "redes antigas sem sub-rede fixa:$antigas -> recriando (containers do projeto reiniciam; volumes ficam)"
    docker network disconnect -f "$REDE_MCP" "$HERMES" >/dev/null 2>&1 || true
    dc down --remove-orphans || erro "não consegui derrubar o projeto para recriar as redes."
  fi
  # force-recreate: a política é lida só na partida do broker.
  if ! dc up -d --build --force-recreate --wait --wait-timeout 180 broker; then
    dc logs --no-color --tail 40 broker || true
    erro "o broker não ficou saudável (últimas linhas do log acima)."
  fi
  # recriar redes pode ter parado os outros containers do projeto: garante todos de pé (sem rebuild)
  dc up -d --no-build "${OUTROS_SERVICOS[@]}" || erro "não consegui subir os demais serviços do projeto."
  info "broker saudável"
}

emitir_token_ingest() {
  passo 6 "Emitindo o token de ingest direto para o volume do arquivador"
  dc exec -T broker python -m plataforma_broker token revogar arquivador </dev/null >/dev/null 2>&1 || true
  # o token só existe no pipe: broker -> container descartável -> /dados/ingest-token (0600, dono 10003)
  if ! dc exec -T broker python -m plataforma_broker token emitir arquivador --tipo ingest </dev/null |
    aux "$VOL_ARQUIVADOR" 'umask 077; cat > /d/.ingest-token.novo &&
      tr -d " \r\n\t" < /d/.ingest-token.novo > /d/ingest-token.tmp; rm -f /d/.ingest-token.novo;
      grep -qE "^[A-Za-z0-9_-]{32,}$" /d/ingest-token.tmp || { rm -f /d/ingest-token.tmp; exit 3; };
      chown 10003:10003 /d/ingest-token.tmp && chmod 0600 /d/ingest-token.tmp &&
      mv /d/ingest-token.tmp /d/ingest-token' >/dev/null 2>&1; then
    erro "não consegui emitir/gravar o token de ingest (nada foi mostrado na tela)."
  fi
  info "token de ingest gravado em /dados/ingest-token do arquivador (não exibido)"
}

emitir_token_agente() {
  passo 7 "Emitindo o token do $AGENTE direto para o perfil no $HERMES"
  local rc
  # Um token que começa com '-' seria lido como opção pelo `hermes config set`: descarta (revoga) e emite outro.
  for _ in 1 2 3; do
    dc exec -T broker python -m plataforma_broker token revogar "$AGENTE" </dev/null >/dev/null 2>&1 || true
    rc=0
    dc exec -T broker python -m plataforma_broker token emitir "$AGENTE" </dev/null |
      docker exec -i "$HERMES" sh -c 'IFS= read -r T || exit 4; [ -n "$T" ] || exit 4
case "$T" in -*) exit 5 ;; esac
exec hermes -p mkt-powerdente config set BROKER_TOKEN "$T"' >/dev/null 2>&1 || rc=$?
    [ "$rc" -ne 5 ] || continue
    break
  done
  [ "$rc" -eq 0 ] || erro "não consegui gravar o token no perfil '$AGENTE' do $HERMES (o perfil existe? rc=$rc)."
  info "BROKER_TOKEN gravado no perfil $AGENTE (não exibido)"
}

conectar_hermes() {
  passo 8 "Conectando o $HERMES à rede net-mcp"
  local redes saida ip
  redes="$(docker inspect -f '{{json .NetworkSettings.Networks}}' "$HERMES" 2>/dev/null || true)"
  if [[ "$redes" == *"\"$REDE_MCP\""* ]]; then
    info "já estava conectado"
  elif ! saida="$(docker network connect "$REDE_MCP" "$HERMES" 2>&1)"; then
    if [[ "$saida" == *"already exists"* ]]; then
      info "já estava conectado"
    else
      erro "docker network connect falhou: $saida"
    fi
  else
    info "conectado"
  fi
  ip="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$REDE_MCP\").IPAddress}}" "$(dc ps -q broker)" 2>/dev/null || true)"
  [ -n "$ip" ] || erro "não achei o IP do broker na net-mcp."
  info "IP do broker na net-mcp: $ip -> no Hermes use http://$ip:$PORTA_MCP/mcp"
}

# espera uma linha casando $2 (ERE, -i) no arquivo $1 por até $3 segundos; imprime a linha; rc 1 = não achou
esperar_linha() {
  local arq="$1" padrao="$2" limite="$3" fim linha vivo
  fim=$((SECONDS + limite))
  while :; do
    linha="$(grep -m1 -iE -e "$padrao" "$arq" || true)"
    if [ -n "$linha" ]; then
      printf '%s\n' "$linha"
      return 0
    fi
    vivo=0
    if [ -n "$LOG_PID" ] && kill -0 "$LOG_PID" 2>/dev/null; then vivo=1; fi
    if [ "$vivo" -eq 0 ] || [ "$SECONDS" -ge "$fim" ]; then
      # última leitura (o acompanhamento pode ter acabado de escrever)
      linha="$(grep -m1 -iE -e "$padrao" "$arq" || true)"
      [ -z "$linha" ] || { printf '%s\n' "$linha"; return 0; }
      return 1
    fi
    sleep "$INTERVALO_LOG"
  done
}

parear_arquivador() {
  passo 9 "Subindo o arquivador (build) e esperando o pareamento"
  local inicio linha codigo
  inicio="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  # força recriar: o arquivador lê o token de ingest só na partida
  dc up -d --build --force-recreate arquivador || erro "não consegui subir o arquivador."
  LOG_TMP="$(mktemp)"
  # comando simples em segundo plano (não a função dc): $! é o PID do próprio docker, que o trap consegue encerrar
  "${DC[@]}" logs -f --no-color --no-log-prefix --since "$inicio" arquivador >"$LOG_TMP" 2>&1 </dev/null &
  LOG_PID=$!
  if linha="$(esperar_linha "$LOG_TMP" 'CODIGO DE PAREAMENTO:|(^|[^[:alpha:]])conectado' "$TEMPO_PAREAMENTO")"; then
    if [[ "$linha" == *"CODIGO DE PAREAMENTO:"* ]]; then
      codigo="${linha##*CODIGO DE PAREAMENTO:}"
      codigo="${codigo//[[:space:]]/}"
      printf '\n  >>> CODIGO DE PAREAMENTO: %s <<<\n\n' "$codigo"
      info "No celular: WhatsApp > Aparelhos conectados > Conectar aparelho > Conectar com número de telefone"
      info "Digite o código acima (vale por poucos minutos)."
      if esperar_linha "$LOG_TMP" '(^|[^[:alpha:]])conectado' "$TEMPO_CONEXAO" >/dev/null; then
        info "arquivador CONECTADO ao WhatsApp."
      else
        info "AVISO: ainda não vi 'conectado' no log. Se o código expirou, rode o script de novo."
      fi
    else
      info "arquivador já pareado e conectado."
    fi
  else
    info "AVISO: nem código nem 'conectado' em ${TEMPO_PAREAMENTO}s. Veja: docker compose -p $PROJETO -f $COMPOSE logs --tail 50 arquivador"
  fi
}

resumo() {
  passo 10 "Resumo"
  dc ps || true
}

main() {
  if [ "$#" -ne 1 ]; then
    echo "uso: bash plataforma-infra/deploy/wa-mvp.sh <numero_do_leon_com_ddi>   (ex.: 5511999990000)" >&2
    exit 2
  fi
  NUMERO="${1//[^0-9]/}"
  if ! [[ "$NUMERO" =~ ^[0-9]{10,15}$ ]]; then
    echo "ERRO: número inválido; use só dígitos com DDI e DDD (10 a 15 dígitos)." >&2
    exit 2
  fi
  verificar_ambiente
  gravar_env
  acertar_volumes
  copiar_politica
  subir_broker
  emitir_token_ingest
  emitir_token_agente
  conectar_hermes
  parear_arquivador
  resumo
}

main "$@"
