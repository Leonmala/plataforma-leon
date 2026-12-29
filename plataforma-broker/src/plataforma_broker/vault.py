"""Vault por agente: anotações em Markdown em `<raiz>/<agente>/` (no volume do broker).

O agente só enxerga a própria pasta: o nome dela vem da identidade autenticada, nunca de parâmetro. Regras de
caminho (a spec da casa dos agentes):
  - relativo e canônico: só `[a-z0-9_-]` e `/`, terminando em `.md`; profundidade até 4 (3 pastas + arquivo);
  - sem `..`, sem barra inicial, sem link simbólico: toda abertura é feita pasta a pasta com `O_NOFOLLOW`
    (e `dir_fd`), então um link plantado no meio do caminho nunca é seguido;
  - arquivo até 256 KB; total da pasta até o limite da política (`limite_mb`); no máximo 2000 arquivos.
Escrita `substituir` é atômica (arquivo temporário + rename); `anexar` concatena exatamente o que foi enviado.
Este módulo só mexe em bytes e caminhos: política, auditoria e envelope ficam em `ferramentas_vault.py`.
"""

from __future__ import annotations

import errno
import io
import os
import re
import secrets
import stat
import tarfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

MAX_ARQUIVO = 256 * 1024
MAX_PROFUNDIDADE = 4
MAX_ARQUIVOS = 2000
MAX_CAMINHO = 200
MODOS = ("substituir", "anexar")

_NOME = r"[a-z0-9_-]+"
_CAMINHO = re.compile(rf"(?:{_NOME}/){{0,{MAX_PROFUNDIDADE - 1}}}{_NOME}\.md")
_PREFIXO = re.compile(rf"{_NOME}(?:/{_NOME}){{0,{MAX_PROFUNDIDADE - 2}}}/?")
_ARQUIVO = re.compile(rf"{_NOME}\.md")
_PASTA = re.compile(_NOME)
_AGENTE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

_FLAGS_PASTA = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class ErroVault(Exception):
    """Falha de vault com código estável (`parametro_invalido`, `nao_encontrado`, `limite_excedido`,
    `negado`, `erro_interno`). A mensagem é fixa: nunca leva caminho nem conteúdo."""

    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(f"{codigo}: {mensagem}")
        self.codigo = codigo
        self.mensagem = mensagem


@dataclass(frozen=True)
class Entrada:
    caminho: str
    bytes: int
    modificado: int  # epoch (s)


def caminho_canonico(valor: object) -> str:
    """Devolve o caminho se ele já é canônico; senão levanta `parametro_invalido` (não normaliza nada)."""
    if not isinstance(valor, str) or len(valor) > MAX_CAMINHO or not _CAMINHO.fullmatch(valor):
        raise ErroVault(
            "parametro_invalido",
            "caminho: minúsculas, dígitos, '-', '_' e '/', até 3 pastas, terminando em .md "
            "(ex.: notas/ideias.md)",
        )
    return valor


def _prefixo_canonico(valor: str | None) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, str) or len(valor) > MAX_CAMINHO or not _PREFIXO.fullmatch(valor):
        raise ErroVault("parametro_invalido", "prefixo: pasta no mesmo formato dos caminhos (ex.: notas)")
    return valor.rstrip("/")


def _erro_os(e: OSError) -> ErroVault:
    if e.errno == errno.ENOENT:
        return ErroVault("nao_encontrado", "arquivo ou pasta inexistente")
    if e.errno in (errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.ENXIO):
        return ErroVault("negado", "caminho não permitido (link simbólico ou tipo de arquivo inválido)")
    return ErroVault("erro_interno", "falha de armazenamento")


class Vault:
    def __init__(self, raiz: Path) -> None:
        self._raiz = Path(raiz)
        self._trava = threading.Lock()  # serializa as escritas (cota e anexar coerentes)

    # --- descritores ------------------------------------------------------------------------------------
    def _abrir_agente(self, agente: str, *, criar: bool) -> int | None:
        if not isinstance(agente, str) or not _AGENTE.fullmatch(agente):
            raise ErroVault("parametro_invalido", "agente inválido")
        base = self._raiz / agente
        try:
            if criar:
                self._raiz.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    os.mkdir(base, 0o700)
                except FileExistsError:
                    pass
            return os.open(base, _FLAGS_PASTA)
        except FileNotFoundError:
            return None
        except OSError as e:
            raise _erro_os(e) from None

    @contextmanager
    def _cadeia(self, agente: str, pastas: list[str], *, criar: bool) -> Iterator[int | None]:
        """Abre a pasta do agente e desce `pastas` uma a uma sem seguir links. None = não existe."""
        abertos: list[int] = []
        try:
            fd = self._abrir_agente(agente, criar=criar)
            if fd is None:
                yield None
                return
            abertos.append(fd)
            for pasta in pastas:
                try:
                    if criar:
                        try:
                            os.mkdir(pasta, 0o700, dir_fd=fd)
                        except FileExistsError:
                            pass
                    fd = os.open(pasta, _FLAGS_PASTA, dir_fd=fd)
                except FileNotFoundError:
                    yield None
                    return
                except OSError as e:
                    raise _erro_os(e) from None
                abertos.append(fd)
            yield fd
        finally:
            for aberto in reversed(abertos):
                os.close(aberto)

    # --- varredura --------------------------------------------------------------------------------------
    def _varrer(self, dfd: int, prefixo: str, nivel: int) -> Iterator[Entrada]:
        """Arquivos `.md` regulares sob `dfd` (links, FIFOs e nomes fora do padrão são ignorados)."""
        with os.scandir(dfd) as it:
            achados = sorted(it, key=lambda x: x.name)
        for item in achados:
            try:
                if item.is_file(follow_symlinks=False) and _ARQUIVO.fullmatch(item.name):
                    st = item.stat(follow_symlinks=False)
                    yield Entrada(f"{prefixo}{item.name}", st.st_size, int(st.st_mtime))
                elif (
                    item.is_dir(follow_symlinks=False)
                    and _PASTA.fullmatch(item.name)
                    and nivel < MAX_PROFUNDIDADE - 1
                ):
                    sub = os.open(item.name, _FLAGS_PASTA, dir_fd=dfd)
                    try:
                        yield from self._varrer(sub, f"{prefixo}{item.name}/", nivel + 1)
                    finally:
                        os.close(sub)
            except OSError:
                continue

    def existe(self, agente: str) -> bool:
        fd = self._abrir_agente(agente, criar=False)
        if fd is None:
            return False
        os.close(fd)
        return True

    def listar(self, agente: str, prefixo: str | None = None) -> list[Entrada]:
        """Arquivos do agente em ordem alfabética do caminho (opcionalmente só os de uma pasta)."""
        filtro = _prefixo_canonico(prefixo)
        with self._cadeia(agente, [], criar=False) as raiz:
            if raiz is None:
                return []
            todos = sorted(self._varrer(raiz, "", 0), key=lambda x: x.caminho)
        if filtro is None:
            return todos
        return [e for e in todos if e.caminho.startswith(filtro + "/")]

    # --- leitura ----------------------------------------------------------------------------------------
    @staticmethod
    def _ler_arquivo(dfd: int, nome: str) -> bytes:
        try:
            # O_NONBLOCK: um FIFO com nome de nota não pode travar o broker (e é recusado logo abaixo)
            fd = os.open(nome, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
        except OSError as e:
            raise _erro_os(e) from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
                raise ErroVault(
                    "negado", "caminho não permitido (link simbólico ou tipo de arquivo inválido)"
                )
            partes: list[bytes] = []
            total = 0
            while True:
                pedaco = os.read(fd, 65536)
                if not pedaco:
                    break
                total += len(pedaco)
                if total > MAX_ARQUIVO:
                    raise ErroVault("erro_interno", "arquivo acima do limite")
                partes.append(pedaco)
            return b"".join(partes)
        except OSError:
            raise ErroVault("erro_interno", "falha de armazenamento") from None
        finally:
            os.close(fd)

    def ler(self, agente: str, caminho: str) -> bytes:
        partes = caminho_canonico(caminho).split("/")
        with self._cadeia(agente, partes[:-1], criar=False) as dfd:
            if dfd is None:
                raise ErroVault("nao_encontrado", "arquivo ou pasta inexistente")
            return self._ler_arquivo(dfd, partes[-1])

    # --- escrita ----------------------------------------------------------------------------------------
    @staticmethod
    def _gravar(dfd: int, nome: str, dados: bytes, modo: str) -> None:
        try:
            existente = os.stat(nome, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            existente = None
        if existente is not None and (not stat.S_ISREG(existente.st_mode) or existente.st_nlink > 1):
            raise ErroVault("negado", "caminho não permitido (link simbólico ou tipo de arquivo inválido)")
        if modo == "anexar":
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open(nome, flags, 0o600, dir_fd=dfd)
            try:
                _escrever_tudo(fd, dados)
                os.fsync(fd)
            finally:
                os.close(fd)
            return
        temporario = f".tmp-{secrets.token_hex(8)}"
        flags_tmp = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(temporario, flags_tmp, 0o600, dir_fd=dfd)
        try:
            try:
                _escrever_tudo(fd, dados)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporario, nome, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(temporario, dir_fd=dfd)
            except OSError:
                pass
            raise
        os.fsync(dfd)

    def escrever(
        self, agente: str, caminho: str, dados: bytes, modo: str, limite_bytes: int
    ) -> tuple[int, int]:
        """Grava e devolve (tamanho do arquivo, total da pasta). Confere arquivo, total e nº de arquivos."""
        partes = caminho_canonico(caminho).split("/")
        if modo not in MODOS:
            raise ErroVault("parametro_invalido", "modo: substituir ou anexar")
        if not dados:
            raise ErroVault("parametro_invalido", "texto: não pode ser vazio")
        if len(dados) > MAX_ARQUIVO:
            raise ErroVault("limite_excedido", f"arquivo acima de {MAX_ARQUIVO // 1024} KB")
        with self._trava:
            with self._cadeia(agente, [], criar=True) as raiz:
                if raiz is None:
                    raise ErroVault("erro_interno", "falha de armazenamento")
                entradas = {e.caminho: e.bytes for e in self._varrer(raiz, "", 0)}
            atual = entradas.get(caminho)
            novo = len(dados) if modo == "substituir" else (atual or 0) + len(dados)
            if novo > MAX_ARQUIVO:
                raise ErroVault("limite_excedido", f"arquivo acima de {MAX_ARQUIVO // 1024} KB")
            total = sum(entradas.values()) - (atual or 0) + novo
            if total > limite_bytes:
                raise ErroVault("limite_excedido", "vault cheio (limite da política)")
            if atual is None and len(entradas) >= MAX_ARQUIVOS:
                raise ErroVault("limite_excedido", f"no máximo {MAX_ARQUIVOS} arquivos")
            with self._cadeia(agente, partes[:-1], criar=True) as dfd:
                if dfd is None:
                    raise ErroVault("erro_interno", "falha de armazenamento")
                try:
                    self._gravar(dfd, partes[-1], dados, modo)
                except OSError as e:
                    raise _erro_os(e) from None
        return novo, total

    # --- backup -----------------------------------------------------------------------------------------
    def exportar(self, agente: str, destino: BinaryIO) -> int:
        """Escreve um tar (fluxo) com os arquivos do agente, `<agente>/<caminho>`. Devolve quantos."""
        entradas = self.listar(agente)
        with tarfile.open(fileobj=destino, mode="w|") as tar:
            for e in entradas:
                dados = self.ler(agente, e.caminho)
                info = tarfile.TarInfo(f"{agente}/{e.caminho}")
                info.size = len(dados)
                info.mtime = e.modificado
                info.mode = 0o600
                tar.addfile(info, io.BytesIO(dados))
        return len(entradas)


def _escrever_tudo(fd: int, dados: bytes) -> None:
    visao = memoryview(dados)
    while visao:
        escritos = os.write(fd, visao)
        visao = visao[escritos:]
