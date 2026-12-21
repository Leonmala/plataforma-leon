#!/usr/bin/env bash
# Portão de fase (G5) da plataforma-leon.
# Protegido por HASH_PORTOES. Lista os aceites da fase anterior que ainda não estão VERIFIED com evidência.
#
# Uso: portao-fase.sh <N> [aceites.csv]     (padrão: <raiz git>/evidencias/aceites.csv)
# Formato do registro: id,estado,evidencia,data  (estados: PENDENTE|CLAIMED|VERIFIED|BROKEN)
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
pendentes=$(awk -F, -v pre="$PREFIXO" \
  'NR > 1 && index($1, pre) == 1 && ($2 != "VERIFIED" || $3 == "") { printf "  %s (%s%s)\n", $1, $2, ($3 == "" ? ", sem evidência" : "") }' \
  "$CSV")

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
