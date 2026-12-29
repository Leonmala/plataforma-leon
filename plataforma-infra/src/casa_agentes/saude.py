"""Sondas de saúde dos dois containers da casa (healthcheck do compose) e leitura local do status.

A imagem da casa não é um serviço web nem tem curl: o healthcheck roda `python -m casa_agentes saude <alvo>`.
Só o código de saída importa (0 = saudável); nada é impresso, para não vazar nada nos logs do Docker.

`obter_status` serve ao deploy/casa.sh: dentro do container do gestor ele lê o próprio token do volume e
consulta o próprio `GET /status`; o token nunca sai do container (nem por argumento nem por variável do host).
"""

import http.client
import json
import socket
from collections.abc import Mapping
from pathlib import Path

from casa_agentes.ambiente import casa_dir
from casa_agentes.reais import SondaGatewayArquivo

ALVOS = ("gateway", "gestor")
LIMITE_CORPO = 64 * 1024


def saudavel(alvo: str, env: Mapping[str, str]) -> bool:
    """`gateway`: o estado gravado pelo gateway diz que roda. `gestor`: o status aceita conexão."""
    if alvo == "gateway":
        return SondaGatewayArquivo(casa_dir(env)).rodando()
    if alvo == "gestor":
        host = env.get("CASA_STATUS_HOST", "")
        try:
            porta = int(env.get("CASA_STATUS_PORT") or "8710")
            socket.create_connection((host, porta), 3).close()
        except (OSError, ValueError):
            return False
        return bool(host)
    return False


def obter_status(env: Mapping[str, str]) -> str | None:
    """JSON do `GET /status` (uma linha, chaves ordenadas) ou None. Sem proxy; só 200 com objeto JSON."""
    host = env.get("CASA_STATUS_HOST", "")
    arquivo = env.get("CASA_STATUS_TOKEN_FILE", "")
    if not host or not arquivo:
        return None
    try:
        token = Path(arquivo).read_text(encoding="utf-8").strip()
        porta = int(env.get("CASA_STATUS_PORT") or "8710")
        conexao = http.client.HTTPConnection(host, porta, timeout=5)
        try:
            conexao.request("GET", "/status", headers={"Authorization": f"Bearer {token}"})
            resposta = conexao.getresponse()
            corpo = resposta.read(LIMITE_CORPO + 1)
        finally:
            conexao.close()
        dados = json.loads(corpo)
    except (OSError, ValueError, http.client.HTTPException):
        return None
    if resposta.status != 200 or len(corpo) > LIMITE_CORPO or not isinstance(dados, dict):
        return None
    return json.dumps(dados, sort_keys=True, ensure_ascii=True)
