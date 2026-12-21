#!/usr/bin/env bash
# Portão de regressão (G3) da plataforma-leon.
# Protegido por HASH_PORTOES: qualquer mudança nesta pasta deixa o CI vermelho até o Leon atualizar a variável.
#
# Uso: regressao.sh [raiz]        (padrão: raiz do repositório git)
# Lê <raiz>/plataforma-infra/portoes/pastas.txt, uma linha "<pasta> <tipo>" por pasta (tipos: python|node|yaml).
# Roda os mesmos comandos fixos na bancada e no CI. Não confia em Makefile nem em addopts.
# Saída: <raiz>/.regressao/ (logs e relatórios) e .regressao/aprovados.txt (testes aprovados).
# rc 0 = verde; rc 1 = vermelho (a última linha nomeia as pastas que falharam).
set -uo pipefail
export LC_ALL=C

RAIZ="$(cd "${1:-$(git rev-parse --show-toplevel)}" && pwd)"
MANIFESTO="$RAIZ/plataforma-infra/portoes/pastas.txt"
SAIDA="$RAIZ/.regressao"
PY="3.12"
PYYAML="pyyaml==6.0.2"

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
    falhas = d.get("numFailedTests", 0)
    pulados = d.get("numPendingTests", 0) + d.get("numTodoTests", 0)
    aprovados = d.get("numPassedTests", 0)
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
  echo "OK $pasta ($n testes)"
}

roda_python() {
  local p="$1"
  etapa "$p" "dependencias" uv sync --locked --quiet --python "$PY" || return 0
  etapa "$p" "ruff" uv run --locked ruff check . || return 0
  etapa "$p" "formato" uv run --locked ruff format --check . || return 0
  etapa "$p" "mypy" uv run --locked mypy || return 0
  etapa "$p" "testes" uv run --locked pytest -o addopts= -p no:cacheprovider -q \
    --junitxml="$SAIDA/$p.xml" || return 0
  somar "$p" pytest "$SAIDA/$p.xml" || return 0
}

roda_node() {
  local p="$1"
  etapa "$p" "dependencias" npm ci --no-audit --no-fund --loglevel=error || return 0
  etapa "$p" "eslint" npx --no-install eslint . || return 0
  etapa "$p" "tsc" npx --no-install tsc --noEmit || return 0
  etapa "$p" "testes" npx --no-install vitest run --reporter=default --reporter=json \
    --outputFile.json="$SAIDA/$p.json" || return 0
  somar "$p" vitest "$SAIDA/$p.json" || return 0
}

roda_yaml() {
  local p="$1"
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
