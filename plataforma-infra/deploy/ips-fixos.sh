#!/usr/bin/env bash
# Liberação dos IPs fixos das redes do projeto (net-mcp, net-ingest, net-aprov, net-casa) antes de subir serviços
# com IP fixo. CARREGADO com `source` por deploy/envio.sh, casa.sh e wa-mvp.sh; não é executável sozinho.
# Quem carrega precisa ter definido: PROJETO, HERMES, dc(), info() e erro() (erro() sai com rc 1).
#
# Falha fechada: tudo é classificado ANTES de qualquer remoção.
#   - IP da tabela com o dono certo (serviço do compose; ou o Hermes, no IP @hermes): nada.
#   - IP ocupado pelo Hermes em outro IP: `network disconnect -f` (conectar_hermes_mcp reconecta no IP certo).
#   - IP ocupado por outro serviço do projeto: `rm -f` do container; o serviço vai para religar_liberados.
#   - IP ocupado por qualquer outro container: erro com o nome e o IP, e nada é removido.

# rede IP dono  (dono = serviço do compose, ou @hermes para o Hermes da Marina, que é externo)
# Mantida igual aos IPs fixos do compose.yaml: test_compose.py confere (guarda de deriva).
IPS_FIXOS=(
  "net-mcp 10.231.10.2 broker"
  "net-mcp 10.231.10.3 casa-gestor"
  "net-mcp 10.231.10.4 hermes-operadores"
  "net-mcp 10.231.10.10 @hermes"
  "net-ingest 10.231.11.2 broker"
  "net-ingest 10.231.11.3 arquivador"
  "net-aprov 10.231.12.2 broker"
  "net-aprov 10.231.12.3 verificador"
  "net-aprov 10.231.12.4 mensageiro"
  "net-casa 10.231.13.2 broker"
  "net-casa 10.231.13.3 casa-gestor"
)
IP_HERMES_MCP="10.231.10.10"
# serviços com profile: só sobem pelo script que os pede (envio.sh --chip), nunca pelo religar_liberados
SERVICOS_DE_PROFILE=(mensageiro)
SERVICOS_LIBERADOS=() # serviços removidos por liberar_ips_fixos (religados depois)
SERVICOS_SUBIDOS=()   # serviços que o próprio script já subiu (não são religados)
HERMES_DESCONECTADO=0 # 1 quando liberar_ips_fixos desconectou o Hermes da net-mcp

# o script marca um serviço como subido para que religar_liberados não o suba de novo
ja_subiu() { SERVICOS_SUBIDOS+=("$1"); }

liberar_ips_fixos() {
  local linha rede ip dono rede_proj nome ipcid rotulo proj svc listagem item
  local -a desconectar=() remover=() removidos=()
  # 1) diagnóstico: só classifica; qualquer `erro` acontece aqui, antes de remover algo
  for linha in "${IPS_FIXOS[@]}"; do
    read -r rede ip dono <<<"$linha"
    rede_proj="${PROJETO}_${rede}"
    listagem="$(docker network inspect -f '{{range .Containers}}{{.Name}} {{.IPv4Address}}{{"\n"}}{{end}}' \
      "$rede_proj" 2>/dev/null || true)"
    while read -r nome ipcid; do
      [ -n "$nome" ] && [ "${ipcid%/*}" = "$ip" ] || continue
      if [ "$nome" = "$HERMES" ]; then
        [ "$dono" = "@hermes" ] || desconectar+=("$rede_proj $nome $ip")
        continue
      fi
      rotulo="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$nome" 2>/dev/null || true)"
      read -r proj svc <<<"$rotulo" || true
      if [ "$proj" = "$PROJETO" ] && [ -n "$svc" ]; then
        [ "$svc" = "$dono" ] && continue
        case " ${removidos[*]-} " in
          *" $nome "*) ;;
          *)
            removidos+=("$nome")
            remover+=("$nome $svc $ip")
            ;;
        esac
        continue
      fi
      erro "IP fixo $ip da rede $rede_proj ocupado por '$nome', que não é do projeto $PROJETO nem o Hermes. Nada foi removido: libere o IP à mão."
    done <<<"$listagem"
  done
  # 2) ações
  for item in "${desconectar[@]}"; do
    read -r rede_proj nome ip <<<"$item"
    docker network disconnect -f "$rede_proj" "$nome" >/dev/null 2>&1 ||
      erro "não consegui desconectar $nome de $rede_proj."
    info "$nome desconectado de $rede_proj (estava no IP fixo $ip de outro serviço)"
    # shellcheck disable=SC2034 # lido por envio.sh (religa o Hermes no IP 10.231.10.10 depois)
    HERMES_DESCONECTADO=1
  done
  for item in "${remover[@]}"; do
    read -r nome svc ip <<<"$item"
    docker rm -f "$nome" >/dev/null 2>&1 || erro "não consegui remover $nome (ocupava o IP fixo $ip)."
    info "$nome removido (ocupava o IP fixo $ip; $svc é religado depois)"
    SERVICOS_LIBERADOS+=("$svc")
  done
}

# sobe de novo os serviços que liberar_ips_fixos removeu e que o script ainda não subiu
religar_liberados() {
  local svc
  for svc in "${SERVICOS_LIBERADOS[@]}"; do
    if [[ " ${SERVICOS_SUBIDOS[*]-} " == *" $svc "* ]]; then continue; fi
    if [[ " ${SERVICOS_DE_PROFILE[*]} " == *" $svc "* ]]; then
      info "$svc tem profile: não é religado aqui"
      continue
    fi
    ja_subiu "$svc" # idempotente: uma 2ª chamada não sobe de novo
    dc up -d --no-build "$svc" >/dev/null || erro "não consegui religar $svc."
    info "$svc religado"
  done
}

# Devolve o que liberar_ips_fixos tirou do ar (serviços e o Hermes na net-mcp). Chamado logo depois do `up` do
# broker, com ou sem sucesso: o arquivador e o Hermes não ficam fora se um passo seguinte falhar.
devolver_liberados() {
  religar_liberados
  [ "$HERMES_DESCONECTADO" -eq 0 ] || conectar_hermes_mcp
  HERMES_DESCONECTADO=0
}

# Põe o Hermes da Marina na net-mcp com o IP fixo 10.231.10.10 (idempotente). Se estiver em outro IP, reconecta.
conectar_hermes_mcp() {
  local rede="${PROJETO}_net-mcp" atual saida
  atual="$(docker network inspect -f '{{range .Containers}}{{.Name}} {{.IPv4Address}}{{"\n"}}{{end}}' "$rede" \
    2>/dev/null | awk -v h="$HERMES" '$1 == h { sub(/\/.*/, "", $2); print $2 }')" || true
  if [ "$atual" = "$IP_HERMES_MCP" ]; then
    info "$HERMES já estava conectado em $IP_HERMES_MCP"
    return 0
  fi
  if [ -n "$atual" ]; then
    docker network disconnect -f "$rede" "$HERMES" >/dev/null 2>&1 ||
      erro "não consegui desconectar $HERMES de $rede (estava em $atual)."
    info "$HERMES estava em $atual: desconectado para entrar em $IP_HERMES_MCP"
  fi
  if ! saida="$(docker network connect --ip "$IP_HERMES_MCP" "$rede" "$HERMES" 2>&1)"; then
    [[ "$saida" == *"already exists"* ]] || erro "docker network connect falhou: $saida"
    info "$HERMES já estava conectado"
    return 0
  fi
  info "$HERMES conectado à net-mcp em $IP_HERMES_MCP"
}
