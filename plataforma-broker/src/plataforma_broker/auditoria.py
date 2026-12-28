"""Auditoria em JSON Lines com hash encadeado (HMAC) e `verify`.

`<dados>/audit/AAAA-MM.jsonl`; cada registro leva seq, ts, agente, ferramenta, decisao, motivo, recursos
(pseudônimos HMAC), args_hash, hash_anterior e hash. Nunca grava conteúdo de mensagem nem argumentos em claro
(`q` entra só como HMAC dentro de `args_hash`), então "esquecer" não precisa reescrever a cadeia.

A chave fica em `<dados>/chave-hmac` (0600). O hash da cadeia também é HMAC: quem só tem acesso de escrita ao
arquivo de log não consegue refazer a cadeia depois de adulterar. Limite conhecido: apagar registros do FIM do
último arquivo não é detectável sem uma âncora externa.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
DECISOES = ("permitido", "negado")
CAMPOS = (
    "seq",
    "ts",
    "agente",
    "ferramenta",
    "decisao",
    "motivo",
    "recursos",
    "args_hash",
    "hash_anterior",
    "hash",
)
_CODIGO = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_ARQUIVO = re.compile(r"^(\d{4})-(\d{2})\.jsonl$")
_MAX_RECURSOS = 200


@dataclass(frozen=True)
class Verificacao:
    ok: bool
    registros: int
    arquivo: str | None = None
    linha: int | None = None
    seq: int | None = None
    motivo: str | None = None


def _agora_utc() -> datetime:
    return datetime.now(UTC)


def _canonico(registro: Mapping[str, Any]) -> bytes:
    return json.dumps(registro, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


class Auditoria:
    def __init__(self, dados: Path, relogio: Callable[[], datetime] = _agora_utc) -> None:
        self._dados = Path(dados)
        self._dir = self._dados / "audit"
        self._relogio = relogio
        self._dados.mkdir(parents=True, exist_ok=True)
        self._dir.mkdir(mode=0o700, exist_ok=True)
        with self._trava():
            chave = self._carregar_chave()
        self._k_rec = hmac.new(chave, b"plataforma-broker/auditoria/recursos/v1", hashlib.sha256).digest()
        self._k_args = hmac.new(chave, b"plataforma-broker/auditoria/args/v1", hashlib.sha256).digest()
        self._k_cadeia = hmac.new(chave, b"plataforma-broker/auditoria/cadeia/v1", hashlib.sha256).digest()

    # --- chave e trava (vale também entre processos: `serve` e CLI) -------------------------------------
    @contextmanager
    def _trava(self) -> Iterator[None]:
        fd = os.open(self._dir / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # fechar o fd solta o flock

    def _carregar_chave(self) -> bytes:
        caminho = self._dados / "chave-hmac"
        if not caminho.exists():
            fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(secrets.token_bytes(32).hex() + "\n")
        os.chmod(caminho, 0o600)
        texto = caminho.read_text(encoding="ascii", errors="replace").strip()
        if not re.fullmatch(r"[0-9a-f]{64}", texto):
            raise ValueError("chave-hmac inválida (esperado 64 hexadecimais)")
        return bytes.fromhex(texto)

    # --- pseudonimização ------------------------------------------------------------------------------
    def pseudonimo(self, recurso: str) -> str:
        return hmac.new(self._k_rec, recurso.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def args_hash(self, args: Mapping[str, Any] | None) -> str:
        canon = json.dumps(args or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
        return hmac.new(self._k_args, canon.encode("ascii"), hashlib.sha256).hexdigest()

    def _hash_registro(self, registro: Mapping[str, Any]) -> str:
        sem_hash = {k: v for k, v in registro.items() if k != "hash"}
        return hmac.new(self._k_cadeia, _canonico(sem_hash), hashlib.sha256).hexdigest()

    # --- escrita --------------------------------------------------------------------------------------
    def _arquivos(self) -> list[Path]:
        return sorted(p for p in self._dir.iterdir() if _ARQUIVO.fullmatch(p.name))

    @staticmethod
    def _ultima_linha(caminho: Path) -> bytes | None:
        with caminho.open("rb") as f:
            f.seek(0, os.SEEK_END)
            tamanho = f.tell()
            lido = min(tamanho, 65536)
            f.seek(tamanho - lido)
            pedaco = f.read(lido)
        linhas = [x for x in pedaco.split(b"\n") if x.strip()]
        return linhas[-1] if linhas else None

    def _ponta_da_cadeia(self) -> tuple[int, str]:
        for arq in reversed(self._arquivos()):
            linha = self._ultima_linha(arq)
            if linha is None:
                continue
            try:
                reg = json.loads(linha)
                return int(reg["seq"]), str(reg["hash"])
            except (ValueError, KeyError, TypeError) as e:
                raise ValueError(f"auditoria corrompida em {arq.name}: rode `audit verify`") from e
        return 0, GENESIS

    def registrar(
        self,
        agente: str,
        ferramenta: str,
        decisao: str,
        motivo: str,
        recursos: Iterable[str] = (),
        args: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Acrescenta um registro. `recursos` entra em claro SÓ aqui: vira pseudônimo HMAC antes de gravar."""
        for nome, valor in (("agente", agente), ("ferramenta", ferramenta), ("motivo", motivo)):
            if not _CODIGO.fullmatch(valor):
                raise ValueError(f"{nome} inválido para auditoria")
        if decisao not in DECISOES:
            raise ValueError(f"decisao inválida: {decisao!r}")
        pseudos = sorted({self.pseudonimo(r) for r in recursos})[:_MAX_RECURSOS]
        agora = self._relogio().astimezone(UTC)
        ts = agora.isoformat(timespec="seconds")
        with self._trava():
            seq, anterior = self._ponta_da_cadeia()
            registro: dict[str, Any] = {
                "seq": seq + 1,
                "ts": ts,
                "agente": agente,
                "ferramenta": ferramenta,
                "decisao": decisao,
                "motivo": motivo,
                "recursos": pseudos,
                "args_hash": self.args_hash(args),
                "hash_anterior": anterior,
            }
            registro["hash"] = self._hash_registro(registro)
            linha = json.dumps(registro, ensure_ascii=True).encode("ascii") + b"\n"
            caminho = self._dir / f"{ts[:7]}.jsonl"
            fd = os.open(caminho, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, linha)
                os.fsync(fd)
            finally:
                os.close(fd)
        return registro

    # --- verificação ----------------------------------------------------------------------------------
    def verify(self) -> Verificacao:
        """Recalcula a cadeia e aponta o 1º registro adulterado (arquivo, linha, seq, motivo)."""
        esperado_seq = 1
        anterior = GENESIS
        total = 0
        for arq in self._arquivos():
            partes = arq.read_bytes().decode("utf-8", errors="replace").split("\n")
            for n, bruto in enumerate(partes, start=1):
                if bruto == "" and n == len(partes):
                    continue  # fim do arquivo (depois do último \n)
                falha = self._conferir(bruto, arq.name, esperado_seq, anterior)
                if isinstance(falha, str):
                    seq_reg = _seq_de(bruto)
                    return Verificacao(False, total, arq.name, n, seq_reg, falha)
                esperado_seq += 1
                anterior = falha[0]
                total += 1
        return Verificacao(True, total)

    def _conferir(self, bruto: str, arquivo: str, esperado_seq: int, anterior: str) -> str | tuple[str]:
        if bruto.strip() == "":
            return "linha_vazia"
        try:
            reg = json.loads(bruto)
        except ValueError:
            return "json_invalido"
        if not isinstance(reg, dict) or set(reg) != set(CAMPOS):
            return "campos_invalidos"
        if reg["seq"] != esperado_seq or isinstance(reg["seq"], bool):
            return "seq_fora_de_ordem"
        if reg["hash_anterior"] != anterior:
            return "hash_anterior_nao_confere"
        if not isinstance(reg["ts"], str) or reg["ts"][:7] != arquivo[:7]:
            return "arquivo_ou_data_incorreto"
        calculado = self._hash_registro(reg)
        if not isinstance(reg["hash"], str) or not hmac.compare_digest(
            calculado.encode(), reg["hash"].encode()
        ):
            return "hash_nao_confere"
        return (calculado,)


def _seq_de(bruto: str) -> int | None:
    try:
        reg = json.loads(bruto)
        seq = reg["seq"]
    except (ValueError, KeyError, TypeError):
        return None
    return seq if isinstance(seq, int) and not isinstance(seq, bool) else None
