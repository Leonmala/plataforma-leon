#!/usr/bin/env bash
# Prova no host da fase 0 (aceites A0.4 a A0.9 da plataforma-leon). Rode como root, no servidor:
#
#   curl -fsSL https://raw.githubusercontent.com/Leonmala/plataforma-leon/main/plataforma-infra/verificar/fase-0.sh | bash
#
# O que faz: baixa compose.yaml, egress/squid.conf e o módulo verificar_host para $DESTINO, sobe o projeto
# compose "plataforma" (containers VAZIOS, redes 10.231.1-5.0/24) e roda as provas. Não derruba nada
# do que já existe no host, não lê env nem faz inspect completo de containers que não são do projeto.
# O log vai para <volume *_hermes-workspace>/evidencias-host/fase-0-<UTC>.txt (a Marina lê em
# /workspace/evidencias-host); sem esse volume, para $DESTINO/evidencias. Sai com o rc do verificador
# (0 = nada falhou, 1 = algo falhou, 2 = abortado antes de subir).
#
# Variáveis: REF (padrão main), BASE_URL, DESTINO (padrão /opt/plataforma-leon), EVIDENCIAS,
#   REINICIAR_DOCKER=1  -> liga o teste A0.7 completo: 'systemctl restart docker'.
#     ATENÇÃO: isso derruba TODOS os containers do servidor (inclusive Hermes e WhatsApp) até o daemon
#     voltar; a ponte do WebUI pode precisar de 'kill -INT 1' depois. Sem essa variável só roda
#     'docker compose restart' no projeto e A0.7 sai como PARCIAL.
#
# Rollback (remove só o projeto "plataforma": containers, redes e volumes dele):
#   docker compose -p plataforma -f /opt/plataforma-leon/compose.yaml down -v
set -euo pipefail

main() {
  local ref base destino evidencias log rc volume mountpoint ts
  ref="${REF:-main}"
  base="${BASE_URL:-https://raw.githubusercontent.com/Leonmala/plataforma-leon/$ref/plataforma-infra}"
  destino="${DESTINO:-/opt/plataforma-leon}"
  evidencias="${EVIDENCIAS:-}"

  if [ "$(id -u)" != "0" ]; then
    echo "ERRO: rode como root (sudo bash ou direto como root): precisa de acesso ao docker e ao volume." >&2
    return 2
  fi
  local ferramenta
  for ferramenta in docker curl python3; do
    if ! command -v "$ferramenta" >/dev/null 2>&1; then
      echo "ERRO: '$ferramenta' não encontrado no PATH." >&2
      return 2
    fi
  done
  if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' </dev/null; then
    echo "ERRO: python3 >= 3.8 é necessário." >&2
    return 2
  fi

  mkdir -p "$destino/egress" "$destino/verificar_host"
  baixar() { curl -fsSL "$base/$1" -o "$destino/$2" </dev/null; }
  baixar compose.yaml compose.yaml
  baixar egress/squid.conf egress/squid.conf
  baixar src/verificar_host/__init__.py verificar_host/__init__.py
  baixar src/verificar_host/fase0.py verificar_host/fase0.py
  chmod -R a+rX "$destino"

  if [ -z "$evidencias" ]; then
    volume="$(docker volume ls --format '{{.Name}}' </dev/null | grep '_hermes-workspace$' | head -n 1 || true)"
    mountpoint=""
    if [ -n "$volume" ]; then
      mountpoint="$(docker volume inspect --format '{{.Mountpoint}}' "$volume" </dev/null || true)"
    fi
    if [ -n "$mountpoint" ]; then
      evidencias="$mountpoint/evidencias-host"
    else
      evidencias="$destino/evidencias"
    fi
  fi
  mkdir -p "$evidencias"
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  log="$evidencias/fase-0-$ts.txt"

  local args=(--compose "$destino/compose.yaml" --log "$log")
  if [ "${REINICIAR_DOCKER:-0}" = "1" ]; then
    args+=(--reiniciar-docker)
  fi

  set +e
  REF="$ref" PYTHONPATH="$destino" python3 -m verificar_host.fase0 "${args[@]}" </dev/null
  rc=$?
  set -e

  chown -R 1000:1000 "$evidencias" 2>/dev/null || true
  echo
  echo "Log: $log"
  echo "Rollback: docker compose -p plataforma -f $destino/compose.yaml down -v"
  return "$rc"
}

# tudo dentro de uma função: com 'curl | bash' o bash só começa a executar depois de ler o script inteiro
main "$@"
