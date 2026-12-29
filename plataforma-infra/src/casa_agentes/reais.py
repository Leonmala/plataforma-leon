"""Implementações reais das interfaces do gestor (git, HTTP do broker, subprocess, relógio, sonda do gateway).

Os testes cobrem estas classes com binários e servidores falsos locais; nada aqui fala com a internet por
conta própria: o `git` sai pelo proxy de saída (HTTPS_PROXY do container) e o broker é alcançado direto,
sem proxy.
"""

import importlib
import json
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from casa_agentes.tipos import (
    SHA_GIT,
    BrokerIndisponivel,
    BrokerNegado,
    BrokerRecusou,
    ErroGestor,
    ErroGit,
    Executor,
    RespostaBroker,
    Resultado,
)

MAX_SAIDA = 64 * 1024
MAX_RESPOSTA_BROKER = 1024 * 1024
OPCOES_GIT = (
    "-c",
    "core.symlinks=false",  # link simbólico do repo vira arquivo de texto: nada aponta para fora do clone
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "protocol.allow=never",
    "-c",
    "protocol.https.allow=always",
    "-c",
    "advice.detachedHead=false",
    "-c",
    "gc.auto=0",
)


class RelogioReal:
    def agora(self) -> float:
        return time.time()

    def monotonico(self) -> float:
        return time.monotonic()

    def dormir(self, segundos: float, /) -> None:
        time.sleep(segundos)


class ExecutorReal:
    """subprocess com tempo máximo; stdout+stderr só em memória (truncados), nunca em arquivo ou log."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = dict(env) if env is not None else None

    def executar(self, cmd: Sequence[str], timeout: float, /) -> Resultado:
        try:
            p = subprocess.run(  # noqa: S603 (comando montado pelo gestor, sem shell)
                list(cmd),
                capture_output=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                check=False,
                env=self._env,
            )
        except FileNotFoundError:
            return Resultado(127, "")
        except PermissionError:
            return Resultado(126, "")
        except subprocess.TimeoutExpired:
            return Resultado(124, "")
        texto = p.stdout[:MAX_SAIDA] + b"\n" + p.stderr[:MAX_SAIDA]
        return Resultado(p.returncode, texto.decode("utf-8", errors="replace"))


class GitReal:
    """Clone raso do main público. Só `fetch` por URL (sem remoto configurado) e `checkout` por commit."""

    def __init__(
        self, url: str, clone: Path, branch: str, executor: Executor, timeout: float = 180.0
    ) -> None:
        if not url.startswith("https://"):
            raise ErroGit
        self.url, self.clone, self.branch = url, clone, branch
        self._executor, self._timeout = executor, timeout

    def _git(self, *args: str) -> Resultado:
        cmd = ["git", *OPCOES_GIT, "-C", str(self.clone), *args]
        return self._executor.executar(cmd, self._timeout)

    def _garantir_repo(self) -> None:
        self.clone.mkdir(parents=True, exist_ok=True)
        if not (self.clone / ".git").exists() and self._git("init", "-q").rc != 0:
            raise ErroGit

    def buscar(self) -> str:
        self._garantir_repo()
        busca = ("fetch", "--depth", "1", "--no-tags", "--no-recurse-submodules", "--", self.url, self.branch)
        if self._git(*busca).rc != 0:
            raise ErroGit
        r = self._git("rev-parse", "--verify", "FETCH_HEAD^{commit}")
        commit = r.saida.strip().splitlines()[0] if r.rc == 0 and r.saida.strip() else ""
        if not SHA_GIT.fullmatch(commit):
            raise ErroGit
        return commit

    def trazer(self, commit: str, /) -> None:
        if not SHA_GIT.fullmatch(commit):
            raise ErroGit
        if self._git("checkout", "--force", "--detach", commit).rc != 0:
            raise ErroGit
        if self._git("clean", "-ffdxq").rc != 0:
            raise ErroGit


class BrokerHttp:
    """Cliente do `POST /admin/aplicar` (rede net-casa, Bearer admin). Sem proxy nem redirecionamento."""

    def __init__(self, url_base: str, token_arquivo: Path, timeout: float = 30.0) -> None:
        if not url_base.startswith("http://"):
            raise BrokerIndisponivel
        self._url = url_base.rstrip("/") + "/admin/aplicar"
        self._token_arquivo = token_arquivo
        self._timeout = timeout
        self._abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SemRedirecionar())

    def aplicar(self, politicas: Mapping[str, str], /) -> RespostaBroker:
        try:
            token = self._token_arquivo.read_text(encoding="utf-8").strip()
        except OSError:
            raise BrokerNegado from None
        if not token:
            raise BrokerNegado
        corpo = json.dumps({"politicas": dict(politicas)}).encode()
        req = urllib.request.Request(  # noqa: S310 (URL http interna validada no construtor)
            self._url,
            data=corpo,
            method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        try:
            with self._abridor.open(req, timeout=self._timeout) as resp:
                bruto = resp.read(MAX_RESPOSTA_BROKER + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 409, 413, 422):
                raise BrokerRecusou from None
            if exc.code in (401, 403):
                raise BrokerNegado from None
            raise BrokerIndisponivel from None
        except (urllib.error.URLError, OSError, ValueError):
            raise BrokerIndisponivel from None
        return _resposta(bruto)


class _SemRedirecionar(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: ARG002
        return None


def _resposta(bruto: bytes) -> RespostaBroker:
    if len(bruto) > MAX_RESPOSTA_BROKER:
        raise BrokerIndisponivel
    try:
        dados = json.loads(bruto)
    except ValueError:
        raise BrokerIndisponivel from None
    if not isinstance(dados, dict):
        raise BrokerIndisponivel
    aplicadas = dados.get("aplicadas", [])
    tokens = dados.get("tokens_novos", {})
    if isinstance(aplicadas, dict):
        aplicadas = list(aplicadas)
    if not isinstance(aplicadas, list) or not isinstance(tokens, dict):
        raise BrokerIndisponivel
    if not all(isinstance(a, str) for a in aplicadas):
        raise BrokerIndisponivel
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in tokens.items()):
        raise BrokerIndisponivel
    return RespostaBroker(aplicadas=list(aplicadas), tokens_novos=dict(tokens))


def origem_fora_do_clone(modulo: ModuleType, clone: Path) -> bool:
    """True se o módulo foi carregado de FORA do clone (o validador/aplicador nunca vem do main puxado)."""
    arquivo = getattr(modulo, "__file__", None)
    if not isinstance(arquivo, str):
        return False
    try:
        Path(arquivo).resolve().relative_to(clone.resolve())
    except ValueError:
        return True
    return False


class ValidadorEmbutido:
    """Validador do pacote instalado na imagem; recusa-se a rodar se o módulo veio do clone."""

    def __init__(self, clone: Path) -> None:
        self._clone = clone

    def validar(self, raiz: Path, /) -> list[str]:
        # import_module devolve o MÓDULO, mesmo que o pacote reexporte a função com o mesmo nome
        modulo = importlib.import_module("casa_agentes.validar")
        if not origem_fora_do_clone(modulo, self._clone):
            raise ErroGestor("validador_indisponivel", transitorio=True)
        # o validador da peça 1 devolve objetos com `.codigo` (ou, no contrato simples, os próprios códigos)
        return [str(getattr(erro, "codigo", erro)) for erro in modulo.validar(raiz)]


def _agente_do_resumo(item: Any) -> dict[str, Any]:
    if isinstance(item, Mapping):
        return dict(item)
    return {
        "nome": getattr(item, "nome", None),
        "ok": getattr(item, "ok", False),
        "erro_curto": getattr(item, "erro_curto", ""),
        "ativo": getattr(item, "ativo", True),
        "avisos": list(getattr(item, "avisos", ())),
    }


class AplicadorEmbutido:
    """Aplicador do pacote instalado. Aceita o resumo como dict ou como objeto com `.agentes` (peça 1)."""

    def __init__(self, clone: Path) -> None:
        self._clone = clone

    def aplicar(self, repo: Path, casa: Path, estado: Path, segredos: Path, /) -> dict[str, Any]:
        modulo = importlib.import_module("casa_agentes.aplicar")
        if not origem_fora_do_clone(modulo, self._clone):
            raise ErroGestor("aplicar_falhou", transitorio=True)
        resumo = modulo.aplicar(repo, casa, estado, segredos)
        if isinstance(resumo, Mapping):
            return dict(resumo)
        return {
            "commit": getattr(resumo, "commit", ""),
            "quando": getattr(resumo, "quando", ""),
            "agentes": [_agente_do_resumo(a) for a in getattr(resumo, "agentes", ())],
        }


class SondaGatewayArquivo:
    """O gateway grava seu estado de execução na raiz da casa; só o campo de estado é lido (sem conteúdo)."""

    def __init__(self, casa: Path) -> None:
        self._arquivo = casa / "gateway_state.json"

    def rodando(self) -> bool:
        try:
            dados = json.loads(self._arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(dados, dict) and dados.get("gateway_state") in ("running", "degraded")
