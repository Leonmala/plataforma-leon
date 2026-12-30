#!/usr/bin/env bash
# shellcheck disable=SC2154  # PROJETO, HERMES, dc, info e erro vêm do deploy que faz o `source` deste arquivo
# Biblioteca dos deploys (wa-mvp.sh, envio.sh, casa.sh): redes da plataforma com IP FIXO. Não roda sozinha.
#
# Problema (pedido 008 no host): com o broker parado, containers de IP dinâmico (o Hermes da Marina, o arquivador,
# um placeholder antigo) pegaram os IPs fixos dele e o `up` falhou com "Address already in use".
# Mecanismo: no compose.yaml cada rede com IP fixo tem `ip_range` na metade de cima da sub-rede (.128/25): os IPs
# dinâmicos saem só dali e os fixos (.2-.127) nunca são tomados. Redes criadas antes da faixa, ou com um IP fixo
# ocupado por outro container, são recriadas aqui: tira o Hermes da net-mcp, `compose down --remove-orphans` (SEM -v:
# volumes ficam), remove a rede que sobrar e deixa o `up` do deploy recriar tudo com a faixa.
# Depois do broker, religar_apos_redes sobe de novo (sem rebuild) os serviços que estavam de pé e devolve o Hermes
# à net-mcp. Espelho do compose conferido por tests/test_redes_sh.py.

# nome|sub-rede|faixa dinâmica|IP fixo=serviço,...
REDES_FIXAS=(
  "net-mcp|10.231.10.0/24|10.231.10.128/25|10.231.10.2=broker,10.231.10.3=casa-gestor"
  "net-ingest|10.231.11.0/24|10.231.11.128/25|10.231.11.2=broker"
  "net-aprov|10.231.12.0/24|10.231.12.128/25|10.231.12.2=broker,10.231.12.3=verificador,10.231.12.4=mensageiro"
  "net-casa|10.231.13.0/24|10.231.13.128/25|10.231.13.2=broker,10.231.13.3=casa-gestor"
)
REDES_RECRIADAS=0
HERMES_DESCONECTADO=0
SERVICOS_ANTES=()

# Imprime o motivo para recriar a rede (nada = em ordem ou inexistente; o `up` cria a que não existe).
_motivo_rede() {
  local nome="$1" sub="$2" faixa="$3" fixos="$4" rede ipam ocupantes par ip svc oc dono
  local -a pares lista
  rede="${PROJETO}_$nome"
  ipam="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}|{{.IPRange}} {{end}}' "$rede" 2>/dev/null)" ||
    return 0
  if [[ " $ipam " != *" $sub|$faixa "* ]]; then
    printf 'sem a faixa dinâmica %s (criada antes dela)' "$faixa"
    return 0
  fi
  ocupantes="$(docker network inspect -f '{{range .Containers}}{{.Name}}={{.IPv4Address}} {{end}}' "$rede" \
    2>/dev/null || true)"
  read -ra lista <<<"$ocupantes"
  IFS=, read -ra pares <<<"$fixos"
  for par in "${pares[@]}"; do
    ip="${par%%=*}"
    svc="${par#*=}"
    for oc in "${lista[@]+"${lista[@]}"}"; do
      dono="${oc%%=*}"
      if [[ "${oc#*=}" == "$ip/"* ]] && [ "$dono" != "${PROJETO}-${svc}-1" ]; then
        printf 'IP fixo %s (do %s) ocupado por %s' "$ip" "$svc" "$dono"
        return 0
      fi
    done
  done
}

reconciliar_redes() {
  local item nome sub faixa fixos motivo rede
  local -a velhas=()
  for item in "${REDES_FIXAS[@]}"; do
    IFS='|' read -r nome sub faixa fixos <<<"$item"
    motivo="$(_motivo_rede "$nome" "$sub" "$faixa" "$fixos")"
    if [ -n "$motivo" ]; then
      info "rede $nome: $motivo"
      velhas+=("${PROJETO}_$nome")
    fi
  done
  if [ "${#velhas[@]}" -eq 0 ]; then
    info "redes com IP fixo em ordem"
    return 0
  fi
  info "recriando as redes com IP fixo (os containers do projeto reiniciam; volumes ficam)"
  mapfile -t SERVICOS_ANTES < <(dc ps --services --status running 2>/dev/null || true)
  if docker network disconnect -f "${PROJETO}_net-mcp" "$HERMES" >/dev/null 2>&1; then
    HERMES_DESCONECTADO=1
  fi
  dc down --remove-orphans || erro "não consegui derrubar o projeto para recriar as redes."
  for rede in "${velhas[@]}"; do
    if docker network inspect "$rede" >/dev/null 2>&1; then
      docker network rm "$rede" >/dev/null ||
        erro "a rede $rede sobrou com containers de fora do projeto (veja: docker network inspect $rede)."
    fi
  done
  REDES_RECRIADAS=1
}

# Chamar DEPOIS do up do broker (também quando ele falha, antes do erro): devolve o que a recriação derrubou
# (sem rebuild; falha só avisa). Sem isso uma falha do broker deixaria o projeto parado e o Hermes fora da net-mcp.
religar_apos_redes() {
  [ "$REDES_RECRIADAS" -eq 1 ] || return 0
  local svc
  for svc in "${SERVICOS_ANTES[@]+"${SERVICOS_ANTES[@]}"}"; do
    [ -n "$svc" ] || continue
    # --profile chip: o mensageiro (profiles: [chip]) também volta se estava de pé; só o serviço citado sobe
    if dc --profile chip up -d --no-build "$svc" >/dev/null 2>&1; then
      info "religado: $svc"
    else
      info "AVISO: não religuei $svc (suba pelo deploy dele)"
    fi
  done
  if [ "$HERMES_DESCONECTADO" -eq 1 ]; then
    if docker network connect "${PROJETO}_net-mcp" "$HERMES" >/dev/null 2>&1; then
      info "$HERMES de volta à net-mcp"
    else
      info "AVISO: não religuei o $HERMES à net-mcp"
    fi
  fi
}
