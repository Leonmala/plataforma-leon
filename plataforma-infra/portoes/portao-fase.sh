#!/usr/bin/env bash
# Portão de fase (G5) da plataforma-leon.
# Lista os aceites da fase anterior que ainda não estão aceitos com evidência.
#
# Uso: portao-fase.sh <N> [aceites.csv]     (padrão: <raiz git>/evidencias/aceites.csv)
# Formato do registro: id,estado,evidencia,data
# Estados: PENDENTE | CLAIMED | BROKEN | qualquer outro -> bloqueiam
#          VERIFIED       -> evidência = link de run do CI deste repositório ou prova de host em evidencias/host/
#          ACEITO-MARINA  -> fato do container da Marina (Leon aceitou em 2026-12-23): arquivo versionado em
#                            evidencias/marina/, data AAAA-MM-DD
#          DECISAO-LEON   -> risco aceito ou liberação dada pelo Leon no chat: arquivo versionado em
#                            evidencias/decisoes/, data AAAA-MM-DD
# Arquivo da Marina NUNCA vale como VERIFIED. Os caminhos de ACEITO-MARINA/DECISAO-LEON são relativos à raiz
# do repositório (pasta acima de evidencias/aceites.csv); o arquivo precisa existir e não pode ser link.
# Ao liberar, o relatório lista à parte tudo que NÃO é VERIFIED, para o Leon ver o que entrou por aceite.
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
RAIZ="$(cd "$(dirname "$CSV")/.." && pwd -P)"
CI_RE='^https://github\.com/Leonmala/plataforma-leon/actions/runs/[0-9]+$'
# Segmento de caminho que não começa com ponto: impede "." e ".." (subir de pasta).
SEG='[A-Za-z0-9_-][A-Za-z0-9._-]*'
HOST_RE="^evidencias/host/${SEG}(/${SEG})*\$"
MARINA_RE="^evidencias/marina/${SEG}(/${SEG})*\$"
DECISAO_RE="^evidencias/decisoes/${SEG}(/${SEG})*\$"
DATA_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}$'

total=0
n_verified=0
n_marina=0
n_decisao=0
pendentes=""
ressalvas=""

# Valida ACEITO-MARINA / DECISAO-LEON; imprime o motivo da recusa (vazio = aceito).
checa_arquivo() {
  local estado="$1" evid="$2" data="$3" padrao="$4"
  if [ -z "$evid" ]; then
    echo "${estado}, sem evidência"
  elif [[ ! "$evid" =~ $padrao ]]; then
    echo "${estado}, evidência inválida: ${evid}"
  elif [ ! -f "$RAIZ/$evid" ] || [ "$(readlink -f -- "$RAIZ/$evid")" != "$RAIZ/$evid" ]; then
    # O caminho canônico tem de ser o próprio caminho: nenhum componente (pasta ou arquivo) pode ser link.
    echo "${estado}, arquivo ausente: ${evid}"
  elif [[ ! "$data" =~ $DATA_RE ]] || [ "$(date -u -d "$data" +%F 2>/dev/null || true)" != "$data" ]; then
    echo "${estado}, sem data válida"
  fi
}

primeira=1
while IFS=, read -r id estado evid data _resto || [ -n "${id:-}" ]; do
  if [ "$primeira" -eq 1 ]; then
    primeira=0
    continue
  fi
  id="${id%$'\r'}"
  estado="${estado%$'\r'}"
  evid="${evid%$'\r'}"
  data="${data%$'\r'}"
  _resto="${_resto%$'\r'}"
  [[ "$id" == "$PREFIXO"* ]] || continue
  total=$((total + 1))
  if [ -n "$_resto" ]; then
    pendentes+="  ${id} (campo extra: ${_resto})"$'\n'
    continue
  fi
  case "$estado" in
    VERIFIED)
      if [ -z "$evid" ]; then
        pendentes+="  ${id} (VERIFIED, sem evidência)"$'\n'
      elif [[ ! "$evid" =~ $CI_RE ]] && [[ ! "$evid" =~ $HOST_RE ]]; then
        pendentes+="  ${id} (VERIFIED, evidência inválida: ${evid})"$'\n'
      else
        n_verified=$((n_verified + 1))
      fi
      ;;
    ACEITO-MARINA | DECISAO-LEON)
      if [ "$estado" = "ACEITO-MARINA" ]; then padrao="$MARINA_RE"; else padrao="$DECISAO_RE"; fi
      motivo="$(checa_arquivo "$estado" "$evid" "$data" "$padrao")"
      if [ -n "$motivo" ]; then
        pendentes+="  ${id} (${motivo})"$'\n'
      else
        ressalvas+="  ${id} (${estado}, ${evid}, ${data})"$'\n'
        if [ "$estado" = "ACEITO-MARINA" ]; then
          n_marina=$((n_marina + 1))
        else
          n_decisao=$((n_decisao + 1))
        fi
      fi
      ;;
    *)
      pendentes+="  ${id} (${estado})"$'\n'
      ;;
  esac
done <"$CSV"

if [ "$total" -eq 0 ]; then
  echo "BLOQUEADA: nenhum aceite da fase $ANT no registro"
  exit 1
fi
if [ -n "$pendentes" ]; then
  echo "BLOQUEADA: a fase $N não pode começar. Aceites da fase $ANT pendentes:"
  printf '%s' "$pendentes"
  exit 1
fi
echo "FASE $N LIBERADA: $total aceites da fase $ANT ($n_verified VERIFIED, $n_marina ACEITO-MARINA, $n_decisao DECISAO-LEON)"
if [ -n "$ressalvas" ]; then
  echo "Aceitos sem prova do CI/host (ver evidência):"
  printf '%s' "$ressalvas"
fi
