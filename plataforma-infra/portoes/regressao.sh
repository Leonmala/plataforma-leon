#!/usr/bin/env bash
# Portão de regressão (G3) da plataforma-leon.
# Protegido por HASH_PORTOES: qualquer mudança nesta pasta deixa o CI vermelho até o Leon atualizar a variável.
#
# Uso: regressao.sh [raiz]        (padrão: raiz do repositório git)
# Lê <raiz>/plataforma-infra/portoes/pastas.txt, uma linha "<pasta> <tipo>" por pasta (tipos: python|node|yaml).
# Roda os mesmos comandos fixos na bancada e no CI. Não confia em Makefile nem nas configs da pasta:
# lint, tipos e testes usam as configs de portoes/python e portoes/node (protegidas pelo hash).
# Saída: <raiz>/.regressao/ (logs e relatórios), aprovados.txt (total) e contagem.txt (por pasta).
# rc 0 = verde; rc 1 = vermelho (a última linha nomeia as pastas que falharam).
set -uo pipefail
export LC_ALL=C

unset PYTEST_ADDOPTS NODE_OPTIONS VIRTUAL_ENV
PORTOES="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RAIZ="$(cd "${1:-$(git rev-parse --show-toplevel)}" && pwd)"
# No CI o manifesto confiável vem do main (PORTAO_MANIFESTO); não passa para os processos filhos.
MANIFESTO="${PORTAO_MANIFESTO:-$RAIZ/plataforma-infra/portoes/pastas.txt}"
unset PORTAO_MANIFESTO
SAIDA="$RAIZ/.regressao"
PY="3.12"
PYYAML="pyyaml==6.0.2"

# A0.13: nenhum arquivo VERSIONADO das pastas do manifesto cita caminho do Hermes ao vivo (hermes-home,
# gateway, sessões, token, fila da bancada). Defesa em profundidade: a bancada já não monta o hermes-home.
# No CI os padrões e as exceções vêm do main (este script e portoes/ são extraídos do commit BASE).
# Limite conhecido: caminho montado em pedaços no código não é pego (a barreira real é o isolamento da bancada).
# Fronteiras (F_INI/F_FIM) evitam falso positivo em nomes parecidos (/opt/database, hermes-homepage, gateway.logrotate).
F_INI='(^|[^[:alnum:]])'
F_FIM='([^[:alnum:]_-]|$)'
PROIBIDOS="/home/hermes(webui)?$F_FIM|/opt/data$F_FIM|/opt/hermes$F_FIM|\\.hermes$F_FIM|${F_INI}hermes[-_]?home$F_FIM"
PROIBIDOS+="|${F_INI}webui-session(-bridge)?$F_FIM|${F_INI}gateway\\.log$F_FIM|\\.github-token$F_FIM|/workspace/\\.bancada$F_FIM"
# Exceções: uma linha "<arquivo relativo à raiz>:<regex ERE>" (o arquivo vai até o 1º ':'; a regex pode ter ':'),
# testada contra o trecho que casou; motivo em comentário (#) na linha de cima. CRLF tolerado. Sem arquivo = sem
# exceções.
PERMITIDOS="$PORTOES/caminhos-permitidos.txt"

rm -rf "$SAIDA"
mkdir -p "$SAIDA"
falhas=()
total=0

falhou() {
  echo "FALHOU $1 ($2)"
  falhas+=("$1")
}

# etapa <pasta> <nome> <comando...>: roda dentro da pasta, acumula o log, nomeia a etapa que falhou.
etapa() {
  local pasta="$1" nome="$2"
  shift 2
  echo "--- $pasta: $nome" >>"$SAIDA/$pasta.log"
  if ! (cd "$RAIZ/$pasta" && "$@") </dev/null >>"$SAIDA/$pasta.log" 2>&1; then
    falhou "$pasta" "$nome"
    return 1
  fi
}

# Conta aprovados a partir do relatório do próprio framework. Qualquer teste pulado = vermelho.
contar() {
  local tipo="$1" relatorio="$2"
  uv run --no-project --quiet --python "$PY" python - "$tipo" "$relatorio" <<'PYEOF'
import json
import sys
import xml.etree.ElementTree as ET

tipo, caminho = sys.argv[1], sys.argv[2]
if tipo == "pytest":
    raiz = ET.parse(caminho).getroot()
    suites = [raiz] if raiz.tag == "testsuite" else list(raiz)
    total = sum(int(s.get("tests", 0)) for s in suites)
    falhas = sum(int(s.get("failures", 0)) + int(s.get("errors", 0)) for s in suites)
    pulados = sum(int(s.get("skipped", 0)) for s in suites)
    aprovados = total - falhas - pulados
else:
    d = json.load(open(caminho))
    total = d.get("numTotalTests", 0)
    falhas = d.get("numFailedTests", 0) + d.get("numFailedTestSuites", 0)
    pulados = d.get("numPendingTests", 0) + d.get("numTodoTests", 0)
    aprovados = d.get("numPassedTests", 0)
    if not pulados and aprovados != total:
        falhas += total - aprovados
if pulados:
    print(f"proibido: {pulados} teste(s) com skip/todo")
    sys.exit(3)
if falhas or aprovados <= 0:
    print(f"falhas={falhas} aprovados={aprovados}")
    sys.exit(1)
print(aprovados)
PYEOF
}

somar() {
  local pasta="$1" tipo="$2" relatorio="$3" n
  if ! n="$(contar "$tipo" "$relatorio" 2>>"$SAIDA/$pasta.log")"; then
    echo "$n" >>"$SAIDA/$pasta.log"
    falhou "$pasta" "contagem: $n"
    return 1
  fi
  total=$((total + n))
  echo "$pasta $n" >>"$SAIDA/contagem.txt"
  echo "OK $pasta ($n testes)"
}

# permitido <arquivo> <trecho>: rc 0 se uma linha de PERMITIDOS cobre esse arquivo e esse trecho.
permitido() {
  local arq="$1" trecho="$2" linha re
  [ -f "$PERMITIDOS" ] || return 1
  while IFS= read -r linha || [ -n "$linha" ]; do
    linha="${linha%$'\r'}"
    [[ -z "$linha" || "$linha" == \#* || "$linha" != *:* ]] && continue
    [[ "${linha%%:*}" == "$arq" ]] || continue
    re="${linha#*:}"
    [ -n "$re" ] || continue
    grep -q -i -E -e "$re" <<<"$trecho" && return 0
  done <"$PERMITIDOS"
  return 1
}

# Etapa `caminhos` (A0.13): roda antes de qualquer outra da pasta. Lê só arquivos versionados (git ls-files),
# inclusive binários (grep -a), não segue links simbólicos (o alvo do link é que é conferido). Conta 1 vez por
# linha. plataforma-infra/portoes/ fica de fora: é o próprio portão (contém os padrões), vem do main no CI e toda
# mudança nele gera aviso + revisão G10. Fora também: submódulos git (não há nenhum; o [ -f ] os pula).
verificar_caminhos() {
  local pasta="$1" lista="$SAIDA/${1//\//__}.arquivos" arq alvo achados achado rc linha_atual n=0
  if ! git -C "$RAIZ" ls-files -z -- "$pasta" >"$lista"; then
    echo "git ls-files falhou: a raiz precisa ser um repositório git"
    return 1
  fi
  if [ ! -s "$lista" ]; then
    echo "nenhum arquivo versionado em $pasta"
    return 1
  fi
  while IFS= read -r -d '' arq; do
    case "$arq" in plataforma-infra/portoes/*) continue ;; esac
    if [ -L "$RAIZ/$arq" ]; then
      alvo="$(readlink "$RAIZ/$arq")"
      if grep -q -i -E -e "$PROIBIDOS" <<<"$alvo" && ! permitido "$arq" "$alvo"; then
        echo "$arq: link simbólico para caminho do Hermes ao vivo"
        n=$((n + 1))
      fi
      continue
    fi
    [ -f "$RAIZ/$arq" ] || continue
    rc=0
    achados="$(grep -n -o -a -i -E -e "$PROIBIDOS" -- "$RAIZ/$arq" | tr -d '\000')" || rc=$?
    if [ "$rc" -gt 1 ]; then
      echo "$arq: não foi possível ler (grep rc=$rc)"
      n=$((n + 1))
      continue
    fi
    [ -n "$achados" ] || continue
    linha_atual=""
    while IFS= read -r achado; do
      [ "${achado%%:*}" != "$linha_atual" ] || continue
      if ! permitido "$arq" "${achado#*:}"; then
        echo "$arq:${achado%%:*}: caminho do Hermes ao vivo (${achado#*:})"
        linha_atual="${achado%%:*}"
        n=$((n + 1))
      fi
    done <<<"$achados"
  done <"$lista"
  if [ "$n" -gt 0 ]; then
    echo "$n linha(s) com caminho do Hermes ao vivo (A0.13); exceção só em portoes/caminhos-permitidos.txt"
    return 1
  fi
  echo "nenhum caminho do Hermes ao vivo em $pasta"
}

roda_python() {
  local p="$1" alvos=()
  [ -d "$RAIZ/$p/src" ] && alvos+=(src)
  [ -d "$RAIZ/$p/tests" ] && alvos+=(tests)
  etapa "$p" "caminhos" verificar_caminhos "$p" || return 0
  etapa "$p" "dependencias" uv sync --locked --quiet --python "$PY" || return 0
  etapa "$p" "ruff" uv run --locked ruff check --config "$PORTOES/python/ruff.toml" . || return 0
  etapa "$p" "formato" uv run --locked ruff format --check --config "$PORTOES/python/ruff.toml" . || return 0
  etapa "$p" "mypy" uv run --locked mypy --config-file "$PORTOES/python/mypy.ini" "${alvos[@]}" || return 0
  etapa "$p" "testes" env PYTHONPATH="$RAIZ/$p/src" uv run --locked pytest -c "$PORTOES/python/pytest.ini" --rootdir=. \
    -p no:cacheprovider -q --junitxml="$SAIDA/$p.xml" tests || return 0
  somar "$p" pytest "$SAIDA/$p.xml" || return 0
}

# As configs protegidas são copiadas para dentro da pasta só durante a regressão
# (o eslint/vitest resolvem os imports a partir do node_modules da pasta) e removidas no fim.
roda_node() {
  local p="$1"
  cp "$PORTOES"/node/portao.* "$RAIZ/$p/"
  roda_node_etapas "$p"
  rm -f "$RAIZ/$p"/portao.eslint.config.mjs "$RAIZ/$p"/portao.tsconfig.json "$RAIZ/$p"/portao.vitest.config.mjs
}

roda_node_etapas() {
  local p="$1"
  etapa "$p" "caminhos" verificar_caminhos "$p" || return 0
  etapa "$p" "dependencias" npm ci --no-audit --no-fund --loglevel=error || return 0
  etapa "$p" "eslint" npx --no-install eslint --config portao.eslint.config.mjs . || return 0
  etapa "$p" "tsc" npx --no-install tsc --noEmit -p portao.tsconfig.json || return 0
  etapa "$p" "testes" npx --no-install vitest run --config portao.vitest.config.mjs \
    --reporter=default --reporter=json --outputFile.json="$SAIDA/$p.json" || return 0
  somar "$p" vitest "$SAIDA/$p.json" || return 0
}

roda_yaml() {
  local p="$1"
  etapa "$p" "caminhos" verificar_caminhos "$p" || return 0
  etapa "$p" "yaml" uv run --no-project --quiet --python "$PY" --with "$PYYAML" python -c '
import pathlib, sys, yaml
arquivos = sorted(p for p in pathlib.Path(".").rglob("*") if p.suffix in (".yml", ".yaml"))
for a in arquivos:
    list(yaml.safe_load_all(a.read_text()))
print(f"{len(arquivos)} arquivo(s) YAML válidos")
' || return 0
  echo "OK $p (yaml)"
}

if [ ! -f "$MANIFESTO" ]; then
  echo "REGRESSAO VERMELHA: manifesto ausente ($MANIFESTO)"
  exit 1
fi

while read -r -u 3 pasta tipo _resto; do
  [[ -z "${pasta:-}" || "$pasta" == \#* ]] && continue
  if [ ! -d "$RAIZ/$pasta" ]; then
    falhou "$pasta" "pasta ausente"
    continue
  fi
  case "${tipo:-}" in
    python) roda_python "$pasta" ;;
    node) roda_node "$pasta" ;;
    yaml) roda_yaml "$pasta" ;;
    *) falhou "$pasta" "tipo desconhecido: ${tipo:-vazio}" ;;
  esac
done 3<"$MANIFESTO"

echo "$total" >"$SAIDA/aprovados.txt"

if [ "${#falhas[@]}" -gt 0 ]; then
  for f in "${falhas[@]}"; do
    if [ -f "$SAIDA/$f.log" ]; then
      echo "===== últimas linhas do log de $f ====="
      tail -n 40 "$SAIDA/$f.log"
    fi
  done
  echo "REGRESSAO VERMELHA: ${falhas[*]} (logs em $SAIDA)"
  exit 1
fi
echo "REGRESSAO VERDE: $total testes aprovados"
