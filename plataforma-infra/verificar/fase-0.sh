#!/usr/bin/env bash
# Prova no host da fase 0 (aceites A0.4 a A0.9 da plataforma-leon). Rode como root, no servidor.
#
# Depois do MVP do arquivo WhatsApp (deploy/wa-mvp.sh) rode DO CLONE, que tem o .env com DONO_NUMERO/PAREAR_NUMERO:
#
#   cd /caminho/do/clone && bash plataforma-infra/verificar/fase-0.sh
#
# Num host sem o MVP (só containers vazios) ainda funciona pela internet:
#
#   curl -fsSL https://raw.githubusercontent.com/Leonmala/plataforma-leon/main/plataforma-infra/verificar/fase-0.sh | bash
#
# O que faz: usa o compose do clone (ou baixa o repositório de $REF para $DESTINO), sobe o projeto compose "plataforma"
# (broker e arquivador com build local; demais containers vazios; redes 10.231.1-5, 10.231.10 e 10.231.11) e roda as
# provas. Broker e arquivador não têm curl/nc: são sondados por um container descartável dentro da rede deles.
# Não derruba nada do que já existe no host, não lê env nem faz inspect completo de containers de fora do projeto.
# Se o MVP já foi implantado, o container `hermes-agent` pode estar na net-mcp (exceção do MVP na A0.8: só o broker:8700).
# O log vai para <volume *_hermes-workspace>/evidencias-host/fase-0-<UTC>.txt (a Marina lê em
# /workspace/evidencias-host); sem esse volume, para $DESTINO/evidencias. Sai com o rc do verificador
# (0 = nada falhou, 1 = algo falhou, 2 = abortado antes de subir).
#
# Variáveis: REF (padrão main), TAR_URL, BAIXAR=1 (força baixar mesmo dentro de um clone), RAIZ_REPO (clone a usar),
#   DESTINO (padrão /opt/plataforma-leon), EVIDENCIAS,
#   REINICIAR_DOCKER=1  -> liga o teste A0.7 completo: 'systemctl restart docker'.
#     ATENÇÃO: isso derruba TODOS os containers do servidor (inclusive Hermes e WhatsApp) até o daemon
#     voltar; a ponte do WebUI pode precisar de 'kill -INT 1' depois. Sem essa variável só roda
#     'docker compose restart' no projeto e A0.7 sai como PARCIAL.
#
# Rollback (remove só o projeto "plataforma": containers, redes e VOLUMES dele, inclusive o banco do broker):
#   docker compose -p plataforma -f <compose usado> down -v
set -euo pipefail

main() {
  local ref tar_url destino evidencias log rc volume mountpoint ts raiz infra compose
  ref="${REF:-main}"
  tar_url="${TAR_URL:-https://codeload.github.com/Leonmala/plataforma-leon/tar.gz/$ref}"
  destino="${DESTINO:-/opt/plataforma-leon}"
  evidencias="${EVIDENCIAS:-}"
  raiz="${RAIZ_REPO:-}"
  if [ -z "$raiz" ] && [ "${BAIXAR:-0}" != "1" ] && [ -n "${BASH_SOURCE[0]:-}" ] \
    && [ -f "$(dirname "${BASH_SOURCE[0]}")/../compose.yaml" ]; then
    raiz="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  fi

  if [ "$(id -u)" != "0" ]; then
    echo "ERRO: rode como root (sudo bash ou direto como root): precisa de acesso ao docker e ao volume." >&2
    return 2
  fi
  local ferramenta
  for ferramenta in docker python3; do
    if ! command -v "$ferramenta" >/dev/null 2>&1; then
      echo "ERRO: '$ferramenta' não encontrado no PATH." >&2
      return 2
    fi
  done
  if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' </dev/null; then
    echo "ERRO: python3 >= 3.8 é necessário." >&2
    return 2
  fi

  if [ -n "$raiz" ]; then
    infra="$raiz/plataforma-infra"
    [ -f "$infra/compose.yaml" ] || { echo "ERRO: $infra/compose.yaml não existe." >&2; return 2; }
    mkdir -p "$destino"
  else
    for ferramenta in curl tar; do
      if ! command -v "$ferramenta" >/dev/null 2>&1; then
        echo "ERRO: '$ferramenta' não encontrado no PATH." >&2
        return 2
      fi
    done
    infra="$destino/plataforma-infra"
    # com o MVP implantado o .env (DONO_NUMERO) está no clone: subir daqui recriaria o broker com o número vazio
    if [ ! -f "$infra/.env" ] \
      && [ -n "$(docker ps -aq --filter label=com.docker.compose.project=plataforma \
        --filter label=com.docker.compose.service=broker </dev/null 2>/dev/null || true)" ]; then
      echo "ERRO: já existe um broker implantado; rode do clone: bash plataforma-infra/verificar/fase-0.sh" >&2
      return 2
    fi
    mkdir -p "$destino"
    curl -fsSL "$tar_url" </dev/null | tar -xz -C "$destino" --strip-components=1
    chmod -R a+rX "$destino"
  fi
  compose="$infra/compose.yaml"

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

  local args=(--compose "$compose" --log "$log")
  if [ "${REINICIAR_DOCKER:-0}" = "1" ]; then
    args+=(--reiniciar-docker)
  fi

  set +e
  REF="$ref" PYTHONPATH="$infra/src" python3 -m verificar_host.fase0 "${args[@]}" </dev/null
  rc=$?
  set -e

  chown -R 1000:1000 "$evidencias" 2>/dev/null || true
  echo
  echo "Log: $log"
  echo "Rollback: docker compose -p plataforma -f $compose down -v"
  return "$rc"
}

# tudo dentro de uma função: com 'curl | bash' o bash só começa a executar depois de ler o script inteiro
main "$@"
