#!/usr/bin/env bash
# Portão de fase (G5) da plataforma-leon.
# Protegido por HASH_PORTOES. Lista os aceites da fase anterior que ainda não estão VERIFIED com evidência.
#
# Uso: portao-fase.sh <N> [aceites.csv]     (padrão: <raiz git>/evidencias/aceites.csv)
# Formato do registro: id,estado,evidencia,data  (estados: PENDENTE|CLAIMED|VERIFIED|BROKEN)
# Evidência válida (G5/G7): link de run do CI deste repositório ou prova de host em evidencias/host/.
# Arquivo escrito pela Marina em outro lugar não conta.
# rc 0 = a fase N pode começar; rc 1 = bloqueada (lista o que falta); rc 2 = uso inválido.
set -euo pipefail
export LC_ALL=C

N="${1:-}"
if [[ ! "$N" =~ ^[0-9]+$ ]]; then
  echo "uso: portao-fase.sh <N> [aceites.csv] (N inválido: '${N}')"
  exit 2
fi
CSV="${2:-$(git rev-parse --show-toplevel)/evidencias/aceites.csv}"
if [ ! -f "$CSV" ]; then
  echo "registro de aceites ausente: $CSV"
  exit 2
fi
if [ "$N" -eq 0 ]; then
  echo "FASE 0 LIBERADA (não há fase anterior)"
  exit 0
fi

ANT=$((N - 1))
PREFIXO="A${ANT}."
total=$(awk -F, -v pre="$PREFIXO" 'NR > 1 && index($1, pre) == 1' "$CSV" | wc -l)
CI_RE='^https://github\.com/Leonmala/plataforma-leon/actions/runs/[0-9]+$'
HOST_RE='^evidencias/host/[A-Za-z0-9._/-]+$'
pendentes=$(awk -F, -v pre="$PREFIXO" -v ci="$CI_RE" -v host="$HOST_RE" '
  NR > 1 && index($1, pre) == 1 {
    if ($2 != "VERIFIED") { printf "  %s (%s)\n", $1, $2 }
    else if ($3 == "") { printf "  %s (VERIFIED, sem evidência)\n", $1 }
    else if ($3 !~ ci && $3 !~ host) { printf "  %s (VERIFIED, evidência inválida: %s)\n", $1, $3 }
  }' "$CSV")

if [ "$total" -eq 0 ]; then
  echo "BLOQUEADA: nenhum aceite da fase $ANT no registro"
  exit 1
fi
if [ -n "$pendentes" ]; then
  echo "BLOQUEADA: a fase $N não pode começar. Aceites da fase $ANT pendentes:"
  echo "$pendentes"
  exit 1
fi
echo "FASE $N LIBERADA: $total aceites da fase $ANT VERIFIED com evidência"
