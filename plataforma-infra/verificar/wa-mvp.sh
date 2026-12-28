#!/usr/bin/env bash
# Prova no host DEPOIS do deploy do MVP (deploy/wa-mvp.sh). Rode como root, no clone do repositório:
#
#   cd /caminho/do/clone && bash plataforma-infra/verificar/wa-mvp.sh
#
# Só LÊ: faz conexões de teste e consultas docker; não muda nada, não imprime env nem token. Sai com 0 se tudo OK,
# 1 se algo FALHOU, 2 se não deu para começar (docker/containers ausentes). Cada linha é "OK: ..." ou "FALHOU: ...".
#
# Prova, com as imagens reais:
#   - endurecimento do broker e do arquivador (read_only, cap_drop ALL, no-new-privileges, pids_limit, UID, sem portas
#     publicadas, só volume nomeado);
#   - do hermes-agent (na net-mcp): a 8700 do broker responde (401 sem token) e a 8701 (ingest) NÃO responde;
#   - o broker escuta cada porta SÓ no IP da rede dela (MCP no IP da net-mcp, ingest no IP da net-ingest);
#   - do arquivador: a 8700 do broker não é alcançável, a 8701 é; sem rota direta para a internet; a internet só
#     pelo egress-proxy e só para o WhatsApp; o token de ingest existe com modo 0600 e dono 10003 (conteúdo nunca lido).
# Limites (não prova): que o conteúdo do token é aceito pelo broker (a ingestão funcionando prova isso) e a política.
set -uo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE="$AQUI/../compose.yaml"
PROJETO="plataforma"
HERMES="${HERMES_CONTAINER:-hermes-agent}"  # nome real do container do Hermes (ex.: o do compose do WebUI)
IP_MCP="10.231.10.2"
IP_INGEST="10.231.11.2"
PORTA_MCP=8700
PORTA_INGEST=8701
FALHAS=0

ok() { printf 'OK: %s\n' "$1"; }
falhou() {
  printf 'FALHOU: %s\n' "$1"
  FALHAS=$((FALHAS + 1))
}
abortar() {
  printf 'ERRO: %s\n' "$1" >&2
  exit 2
}

# tenta_tcp <container> <host> <porta>: rc 0 se conecta (python3 no hermes/broker); 3 s de limite
tenta_py() {
  docker exec "$1" python3 -c 'import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 3).close()' \
    "$2" "$3" </dev/null >/dev/null 2>&1
}
# o arquivador só tem node
tenta_node() {
  docker exec "$1" node -e 'require("net").connect({host: process.argv[1], port: +process.argv[2], timeout: 3000}).on("connect", () => process.exit(0)).on("error", () => process.exit(1)).on("timeout", () => process.exit(1))' \
    "$2" "$3" </dev/null >/dev/null 2>&1
}
# CONNECT pelo proxy: imprime o código HTTP da resposta (200 = túnel aberto)
connect_proxy() {
  docker exec "$1" node -e 'const s = require("net").connect({host: "egress-proxy", port: 3128, timeout: 8000}); s.on("connect", () => s.write("CONNECT " + process.argv[1] + ":443 HTTP/1.1\r\nHost: " + process.argv[1] + ":443\r\n\r\n")); s.on("data", (d) => { console.log(String(d).split(" ")[1]); process.exit(0); }); s.on("error", () => { console.log("erro"); process.exit(1); }); s.on("timeout", () => { console.log("timeout"); process.exit(1); });' \
    "$2" </dev/null 2>/dev/null
}

espera_conecta() { # <descrição> <esperado: sim|nao> <comando...>
  local desc="$1" esperado="$2" rc=0
  shift 2
  "$@" || rc=$?
  if [ "$esperado" = sim ] && [ "$rc" -eq 0 ]; then
    ok "$desc: conecta (esperado)"
  elif [ "$esperado" = nao ] && [ "$rc" -ne 0 ]; then
    ok "$desc: NÃO conecta (esperado)"
  else
    falhou "$desc: esperado $esperado conectar, rc=$rc"
  fi
}

endurecimento() { # <serviço> <uid>
  local nome="$1" uid="$2" ct linha
  ct="$(docker compose -p "$PROJETO" -f "$COMPOSE" ps -q "$nome" </dev/null 2>/dev/null | head -n 1)"
  [ -n "$ct" ] || { falhou "$nome: container não encontrado"; return; }
  linha="$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}|{{.HostConfig.CapDrop}}|{{.HostConfig.CapAdd}}|{{.HostConfig.SecurityOpt}}|{{.HostConfig.PidsLimit}}|{{.Config.User}}|{{len .HostConfig.PortBindings}}|{{.HostConfig.Privileged}}|{{.HostConfig.NetworkMode}}' "$ct" 2>/dev/null)"
  IFS='|' read -r ro capdrop capadd secopt pids user portas priv modo <<<"$linha"
  [ "$ro" = true ] && ok "$nome: raiz somente leitura" || falhou "$nome: raiz gravável ($ro)"
  [[ "$capdrop" == *ALL* ]] && ok "$nome: cap_drop ALL" || falhou "$nome: sem cap_drop ALL ($capdrop)"
  { [ "$capadd" = "[]" ] || [ "$capadd" = "<no value>" ] || [ -z "$capadd" ]; } && ok "$nome: sem cap_add" || falhou "$nome: cap_add $capadd"
  [[ "$secopt" == *no-new-privileges* ]] && ok "$nome: no-new-privileges" || falhou "$nome: sem no-new-privileges ($secopt)"
  { [ "${pids:-0}" -gt 0 ] 2>/dev/null && [ "$pids" -le 256 ]; } && ok "$nome: pids_limit $pids" || falhou "$nome: pids_limit '$pids'"
  [ "$user" = "$uid:$uid" ] && ok "$nome: usuário $user" || falhou "$nome: usuário '$user' (esperado $uid:$uid)"
  [ "$portas" = 0 ] && ok "$nome: nenhuma porta publicada" || falhou "$nome: portas publicadas ($portas)"
  [ "$priv" = false ] && ok "$nome: sem privileged" || falhou "$nome: privileged ($priv)"
  [[ "$modo" != host && "$modo" != container:* ]] && ok "$nome: rede do próprio projeto" || falhou "$nome: network_mode $modo"
  local montagens
  montagens="$(docker inspect -f '{{range .Mounts}}{{.Type}}:{{.Destination}} {{end}}' "$ct" 2>/dev/null)"
  if [[ "$montagens" == *bind:* || "$montagens" == *docker.sock* ]]; then
    falhou "$nome: mount bind/docker.sock ($montagens)"
  else
    ok "$nome: só volume e tmpfs"
  fi
}

main() {
  [ "$(id -u)" = "0" ] || abortar "rode como root."
  command -v docker >/dev/null 2>&1 || abortar "docker não encontrado."
  docker inspect -f '{{.State.Running}}' "$HERMES" >/dev/null 2>&1 || abortar "container '$HERMES' não existe."
  local broker arquivador
  broker="$(docker compose -p "$PROJETO" -f "$COMPOSE" ps -q broker </dev/null 2>/dev/null | head -n 1)"
  arquivador="$(docker compose -p "$PROJETO" -f "$COMPOSE" ps -q arquivador </dev/null 2>/dev/null | head -n 1)"
  [ -n "$broker" ] || abortar "container do broker não encontrado (rode deploy/wa-mvp.sh)."
  [ -n "$arquivador" ] || abortar "container do arquivador não encontrado (rode deploy/wa-mvp.sh)."

  echo "== endurecimento (imagens reais)"
  endurecimento broker 10001
  endurecimento arquivador 10003

  echo "== do $HERMES (rede net-mcp)"
  local codigo
  codigo="$(docker exec "$HERMES" python3 -c 'import sys, urllib.request, urllib.error
try:
    urllib.request.urlopen(sys.argv[1], timeout=5)
    print(200)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception:
    print("erro")' "http://$IP_MCP:$PORTA_MCP/mcp" </dev/null 2>/dev/null || true)"
  codigo="$(tr -d '[:space:]' <<<"$codigo")"
  if [ "$codigo" = 401 ]; then
    ok "broker $IP_MCP:$PORTA_MCP/mcp responde 401 sem token"
  else
    falhou "broker $IP_MCP:$PORTA_MCP/mcp sem token respondeu '$codigo' (esperado 401)"
  fi
  espera_conecta "$HERMES -> broker $IP_INGEST:$PORTA_INGEST (ingest)" nao tenta_py "$HERMES" "$IP_INGEST" "$PORTA_INGEST"
  espera_conecta "$HERMES -> broker $IP_MCP:$PORTA_INGEST (8701 no IP da MCP)" nao tenta_py "$HERMES" "$IP_MCP" "$PORTA_INGEST"
  espera_conecta "$HERMES -> broker (nome) :$PORTA_INGEST" nao tenta_py "$HERMES" broker "$PORTA_INGEST"

  echo "== o broker escuta cada porta só no IP da rede dela"
  espera_conecta "broker $IP_MCP:$PORTA_MCP" sim tenta_py "$broker" "$IP_MCP" "$PORTA_MCP"
  espera_conecta "broker $IP_INGEST:$PORTA_INGEST" sim tenta_py "$broker" "$IP_INGEST" "$PORTA_INGEST"
  espera_conecta "broker $IP_MCP:$PORTA_INGEST" nao tenta_py "$broker" "$IP_MCP" "$PORTA_INGEST"
  espera_conecta "broker $IP_INGEST:$PORTA_MCP" nao tenta_py "$broker" "$IP_INGEST" "$PORTA_MCP"
  espera_conecta "broker 127.0.0.1:$PORTA_MCP" nao tenta_py "$broker" 127.0.0.1 "$PORTA_MCP"

  echo "== do arquivador"
  espera_conecta "arquivador -> broker $IP_INGEST:$PORTA_INGEST" sim tenta_node "$arquivador" "$IP_INGEST" "$PORTA_INGEST"
  espera_conecta "arquivador -> broker $IP_MCP:$PORTA_MCP" nao tenta_node "$arquivador" "$IP_MCP" "$PORTA_MCP"
  espera_conecta "arquivador -> broker (nome) :$PORTA_MCP" nao tenta_node "$arquivador" broker "$PORTA_MCP"
  espera_conecta "arquivador -> internet direta 1.1.1.1:443" nao tenta_node "$arquivador" 1.1.1.1 443
  local via
  via="$(connect_proxy "$arquivador" web.whatsapp.com || true)"
  [ "$(tr -d '[:space:]' <<<"$via")" = 200 ] && ok "arquivador -> web.whatsapp.com:443 pelo egress-proxy: túnel aberto" || falhou "arquivador -> web.whatsapp.com pelo proxy respondeu '$via' (esperado 200)"
  via="$(connect_proxy "$arquivador" example.com || true)"
  [ "$(tr -d '[:space:]' <<<"$via")" = 403 ] && ok "arquivador -> example.com pelo egress-proxy: recusado (403)" || falhou "arquivador -> example.com pelo proxy respondeu '$via' (esperado 403)"

  echo "== token de ingest no volume do arquivador (conteúdo não é lido)"
  local meta
  meta="$(docker exec "$arquivador" stat -c '%a %u' /dados/ingest-token </dev/null 2>/dev/null || true)"
  [ "$meta" = "600 10003" ] && ok "/dados/ingest-token modo 600, dono 10003" || falhou "/dados/ingest-token: '$meta' (esperado '600 10003')"

  echo
  if [ "$FALHAS" -eq 0 ]; then
    echo "RESULTADO: tudo OK"
    return 0
  fi
  echo "RESULTADO: $FALHAS prova(s) FALHARAM"
  return 1
}

main "$@"
