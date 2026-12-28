#!/usr/bin/env bash
# Autoriza o Google (Gmail: leitura e envio num login só; hoje o broker só LÊ) no broker. Rode NO HOST, como root,
# a partir do clone do repositório.
#
#   1) bash plataforma-infra/deploy/google-autorizar.sh <caminho_do_cliente.json>
#        copia o JSON do cliente OAuth (tipo "installed", baixado do console do projeto Google) para o volume do
#        broker (/dados/google/cliente.json, dono do broker, 0600), recopia a política do mkt-powerdente, sobe o
#        broker de novo (build; a política e o código novo só valem depois disso) e mostra a URL de autorização.
#   2) Abra a URL no navegador, entre com a conta Google e autorize. O navegador vai para http://localhost/?code=...
#        (a página não carrega, é esperado): copie o endereço COMPLETO da barra e rode
#        bash plataforma-infra/deploy/google-autorizar.sh --codigo '<endereço copiado>'
#
# Nada de token na tela: o script não lê nem imprime token; o endereço de retorno segue para o broker por stdin
# (não fica na lista de processos do container) e só o broker grava /dados/google/token.json (0600).
# Idempotente: pode rodar de novo (reautoriza). Antes disso o broker precisa existir (deploy/wa-mvp.sh já rodou).
set -euo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA="$(cd "$AQUI/.." && pwd)"
COMPOSE="$INFRA/compose.yaml"
POLITICA="$AQUI/politicas/mkt-powerdente.yaml"
PROJETO="plataforma"
VOL_BROKER="${PROJETO}_broker-dados"
UID_BROKER="10001"
MAX_CLIENTE=65536
IMAGEM_AUX=""
CLIENTE=""

passo() { printf '\n[%s] %s\n' "$1" "$2"; }
info() { printf '    %s\n' "$1"; }
erro() {
  printf 'ERRO: %s\n' "$1" >&2
  exit 1
}
uso() {
  cat >&2 <<'USO'
uso: bash plataforma-infra/deploy/google-autorizar.sh <caminho_do_cliente.json>
     bash plataforma-infra/deploy/google-autorizar.sh --codigo '<endereço de retorno ou só o code>'
USO
  exit 2
}

DC=(docker compose -p "$PROJETO" --project-directory "$INFRA" -f "$COMPOSE")
dc() { "${DC[@]}" "$@"; }

# Container descartável (imagem do compose, fixada por digest) como root, sem rede: os serviços têm cap_drop ALL e
# não conseguem acertar o dono do próprio volume. Stdin vai para o script.
aux() {
  local volume="$1" script="$2"
  docker run --rm -i --network none --read-only --user 0:0 --cap-drop ALL \
    --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --security-opt no-new-privileges:true \
    --entrypoint sh -v "$volume:/d" "$IMAGEM_AUX" -c "$script"
}

verificar_ambiente() {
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
}

verificar_cliente() {
  [ -f "$CLIENTE" ] && [ ! -L "$CLIENTE" ] || erro "não achei o arquivo do cliente: $CLIENTE"
  local tamanho
  tamanho="$(wc -c <"$CLIENTE" | tr -d '[:space:]')"
  if [ "$tamanho" -lt 20 ] || [ "$tamanho" -gt "$MAX_CLIENTE" ]; then
    erro "o arquivo do cliente tem tamanho estranho (${tamanho} bytes); baixe de novo o JSON do console do Google."
  fi
  if ! grep -q '"installed"' "$CLIENTE" || ! grep -q '"client_id"' "$CLIENTE" || ! grep -q '"client_secret"' "$CLIENTE"; then
    erro "isto não parece o JSON de um cliente OAuth do tipo \"installed\" (app para computador)."
  fi
}

copiar_cliente() {
  passo 2 "Copiando o cliente OAuth para o volume do broker (dono $UID_BROKER, 0600)"
  docker volume inspect "$VOL_BROKER" >/dev/null 2>&1 || erro "o volume $VOL_BROKER não existe: rode antes o deploy/wa-mvp.sh."
  aux "$VOL_BROKER" "mkdir -p /d/google && chown $UID_BROKER:$UID_BROKER /d/google && chmod 0700 /d/google &&
    umask 077 && cat > /d/google/cliente.json.novo && chown $UID_BROKER:$UID_BROKER /d/google/cliente.json.novo &&
    chmod 0600 /d/google/cliente.json.novo && mv /d/google/cliente.json.novo /d/google/cliente.json" \
    <"$CLIENTE" || erro "não consegui gravar o cliente no volume do broker."
  info "/dados/google/cliente.json (conteúdo não exibido)"
}

copiar_politica() {
  passo 3 "Copiando a política do mkt-powerdente para o broker"
  [ -f "$POLITICA" ] || erro "não achei a política $POLITICA."
  aux "$VOL_BROKER" 'mkdir -p /d/politicas && cat > /d/politicas/mkt-powerdente.yaml &&
    chown -R 10001:10001 /d/politicas && chmod 0750 /d/politicas && chmod 0640 /d/politicas/mkt-powerdente.yaml' \
    <"$POLITICA" || erro "não consegui gravar a política no volume do broker."
  info "/dados/politicas/mkt-powerdente.yaml"
}

subir_broker() {
  passo 4 "Subindo o broker com o código novo (build) e esperando ficar saudável"
  # o broker lê a política só na partida e precisa do egress-proxy para falar com o Google
  dc up -d --no-build egress-proxy || erro "não consegui subir o egress-proxy."
  if ! dc up -d --build --force-recreate --wait --wait-timeout 180 broker; then
    dc logs --no-color --tail 40 broker || true
    erro "o broker não ficou saudável (últimas linhas do log acima)."
  fi
  info "broker saudável"
}

mostrar_url() {
  passo 5 "Gerando a URL de autorização (Gmail: leitura e envio)"
  if ! dc exec -T broker python -m plataforma_broker google url </dev/null; then
    erro "o broker não gerou a URL (veja a mensagem acima)."
  fi
  printf '\n  Abra a URL acima no navegador, entre com a conta Google e autorize.\n'
  info "O navegador vai para http://localhost/?code=... (a página não abre; é esperado)."
  info "Copie o endereço COMPLETO da barra e rode:"
  info "bash plataforma-infra/deploy/google-autorizar.sh --codigo '<endereço copiado>'"
}

enviar_codigo() {
  local entrada="$1" rodando
  verificar_ambiente
  rodando="$(dc ps -q broker 2>/dev/null || true)"
  [ -n "$rodando" ] || erro "o broker não está rodando: rode antes o google-autorizar.sh com o caminho do cliente.json."
  passo 1 "Enviando o código ao broker (por stdin; não aparece em processo nenhum)"
  # `-` faz o broker ler o endereço de retorno do stdin. A saída (só 'OK: ...' ou o erro) passa direto.
  if ! printf '%s' "$entrada" | dc exec -T broker python -m plataforma_broker google codigo -; then
    erro "a autorização não foi concluída. Se o código expirou, rode de novo com o caminho do cliente.json."
  fi
}

main() {
  case "${1:-}" in
    --codigo)
      [ "$#" -eq 2 ] && [ -n "${2:-}" ] || uso
      enviar_codigo "$2"
      ;;
    "" | -*) uso ;;
    *)
      [ "$#" -eq 1 ] || uso
      CLIENTE="$1"
      verificar_cliente
      passo 1 "Conferindo docker e compose"
      verificar_ambiente
      IMAGEM_AUX="$(grep -oE 'curlimages/curl:[^"[:space:]]+@sha256:[0-9a-f]{64}' "$COMPOSE" | head -n 1 || true)"
      [ -n "$IMAGEM_AUX" ] || erro "não achei a imagem auxiliar fixada no compose.yaml."
      copiar_cliente
      copiar_politica
      subir_broker
      mostrar_url
      ;;
  esac
}

main "$@"
