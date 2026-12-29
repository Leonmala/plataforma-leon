"""Servidor do `GET /status` do gestor (HTTP stdlib, Bearer de CASA_STATUS_TOKEN_FILE).

Campos FIXOS e filtrados um a um: nada que o repo, os agentes ou o LLM escreveram passa daqui (nome de agente,
commit, momento, inteiros, booleanos e códigos enumerados). Erros HTTP também são só códigos.
"""

import hmac
import json
import threading
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from casa_agentes.tipos import AVISOS_DE_CANAL, MOMENTO, NOME_AGENTE, SHA_GIT, codigo_seguro

LIMITE_AGENTES = 50
LIMITE_INTEIRO = 1_000_000_000


def _commit(valor: object) -> str | None:
    return valor if isinstance(valor, str) and SHA_GIT.fullmatch(valor) else None


def _momento(valor: object) -> str | None:
    return valor if isinstance(valor, str) and MOMENTO.fullmatch(valor) else None


def _inteiro(valor: object) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        return 0
    return max(0, min(valor, LIMITE_INTEIRO))


def _fumaca(valor: object) -> dict[str, Any]:
    bruto = valor if isinstance(valor, Mapping) else {}
    return {
        "passou": _inteiro(bruto.get("passou")),
        "falhou": _inteiro(bruto.get("falhou")),
        "quando": _momento(bruto.get("quando")),
    }


AVISOS_STATUS = AVISOS_DE_CANAL


def _avisos(valor: object) -> list[str]:
    if not isinstance(valor, list):
        return []
    return sorted({a for a in valor if isinstance(a, str) and a in AVISOS_STATUS})


def _agente(valor: object) -> dict[str, Any] | None:
    if not isinstance(valor, Mapping):
        return None
    nome = valor.get("nome")
    if not isinstance(nome, str) or not NOME_AGENTE.fullmatch(nome):
        return None
    return {
        "nome": nome,
        "ativo": valor.get("ativo") is True,
        "aplicado_ok": valor.get("aplicado_ok") is True,
        "avisos": _avisos(valor.get("avisos")),
        "fumaca": _fumaca(valor.get("fumaca")),
    }


def montar_status(bruto: Mapping[str, Any]) -> dict[str, Any]:
    """Projeta o estado do gestor nos campos fixos do status; o que não for do formato vira nulo/zero."""
    agentes_brutos = bruto.get("agentes")
    agentes: list[dict[str, Any]] = []
    if isinstance(agentes_brutos, list):
        for item in agentes_brutos[:LIMITE_AGENTES]:
            ag = _agente(item)
            if ag is not None:
                agentes.append(ag)
    gateway = bruto.get("gateway")
    gw = gateway if isinstance(gateway, Mapping) else {}
    erro = bruto.get("erro_validacao_curto")
    return {
        "commit_aplicado": _commit(bruto.get("commit_aplicado")),
        "aplicado_em": _momento(bruto.get("aplicado_em")),
        "commit_remoto": _commit(bruto.get("commit_remoto")),
        "erro_validacao_curto": codigo_seguro(erro) if isinstance(erro, str) else None,
        "agentes": agentes,
        "gateway": {"rodando": gw.get("rodando") is True, "reinicios": _inteiro(gw.get("reinicios"))},
    }


def _token_do_arquivo(arquivo: Path) -> bytes:
    try:
        return arquivo.read_text(encoding="utf-8").strip().encode()
    except OSError:
        return b""


class ServidorStatus:
    """Sobe o servidor numa thread. O token é relido do arquivo a cada pedido (rotação sem reiniciar)."""

    def __init__(
        self,
        host: str,
        porta: int,
        token_arquivo: Path,
        provedor: Callable[[], Mapping[str, Any]],
    ) -> None:
        servidor_ref = self

        class Tratador(BaseHTTPRequestHandler):
            timeout = 5  # segundos por conexão: cliente lento não prende a thread
            server_version = "casa-status"
            sys_version = ""

            def _responder(self, codigo_http: int, corpo: Mapping[str, Any]) -> None:
                dados = json.dumps(corpo, ensure_ascii=True, sort_keys=True).encode()
                self.send_response(codigo_http)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(dados)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(dados)

            def _autorizado(self) -> int:
                """0 = ok; senão o status HTTP da recusa."""
                token = _token_do_arquivo(servidor_ref.token_arquivo)
                if not token:
                    return 503
                cabecalho = self.headers.get("Authorization", "")
                if not cabecalho.startswith("Bearer "):
                    return 401
                enviado = cabecalho[len("Bearer ") :].strip().encode()
                return 0 if hmac.compare_digest(enviado, token) else 401

            def do_GET(self) -> None:
                if self.path != "/status":
                    self._responder(404, {"erro": "nao_encontrado"})
                    return
                recusa = self._autorizado()
                if recusa == 503:
                    self._responder(503, {"erro": "sem_token"})
                    return
                if recusa:
                    self._responder(401, {"erro": "nao_autorizado"})
                    return
                try:
                    corpo = montar_status(servidor_ref.provedor())
                except Exception:  # noqa: BLE001 (o status nunca cai por causa do provedor; só devolve o código)
                    self._responder(500, {"erro": "erro_interno"})
                    return
                self._responder(200, corpo)

            def _metodo_nao_permitido(self) -> None:
                self._responder(405, {"erro": "metodo_nao_permitido"})

            do_POST = do_PUT = do_DELETE = do_PATCH = _metodo_nao_permitido  # noqa: N815

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return  # sem log de acesso: o caminho/consulta não pode vazar para os logs

        self.token_arquivo = token_arquivo
        self.provedor = provedor
        self._servidor = ThreadingHTTPServer((host, porta), Tratador)
        self._servidor.daemon_threads = True
        self._thread: threading.Thread | None = None

    @property
    def porta(self) -> int:
        return int(self._servidor.server_address[1])

    def iniciar(self) -> None:
        self._thread = threading.Thread(target=self._servidor.serve_forever, name="casa-status", daemon=True)
        self._thread.start()

    def parar(self) -> None:
        self._servidor.shutdown()
        self._servidor.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
