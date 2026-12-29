"""Validador da planta (`perfis-operadores/` + políticas): esquema fechado, nomes, toolsets, SOUL, segredos.

`python -m casa_agentes validar <raiz_repo>`. As mensagens de erro nunca repetem o trecho achado (o log do CI
é público): trazem o código, o caminho relativo e, no máximo, o nome da regra e a linha.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from casa_agentes.constantes import (
    LIMITE_ARQUIVO,
    LIMITE_SKILL,
    LIMITE_SOUL,
    MARCA_BLOCO,
    MAX_FUMACA,
    MAX_SKILLS,
    NOMES_RESERVADOS,
    PADRAO_NOME,
    PADRAO_SKILL,
    PASTA_PLANTA,
    PASTA_POLITICAS,
    PLATAFORMAS_CONHECIDAS,
    TOOLSET_BROKER,
    TOOLSET_MEMORIA,
    TOOLSETS_PERMITIDOS,
    VARIAVEL_DA_CHAVE,
    VERSAO_PLANTA,
)
from casa_agentes.politica import FERRAMENTAS_VAULT, PoliticaInvalida, carregar_yaml, checar_politica
from casa_agentes.varredura import varrer

_CONTROLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MODELO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
_CHAVES_CASA = frozenset({"versao", "agentes"})
_CHAVES_AGENTE = frozenset({"nome", "descricao", "modelo", "memoria", "vault", "plataformas", "toolsets"})
_OBRIGATORIAS_AGENTE = ("nome", "descricao", "modelo", "memoria")
_CHAVES_FUMACA = frozenset({"pergunta", "espera_regex", "deve_negar"})
_FALHOU = object()  # sentinela: o arquivo não pôde ser lido (o erro já foi registrado)


@dataclass(frozen=True)
class Erro:
    """Um problema da planta. `codigo` é enumerado; `detalhe` nunca traz o conteúdo achado."""

    codigo: str
    onde: str
    detalhe: str = ""

    def __str__(self) -> str:
        return f"{self.codigo}: {self.onde}" + (f": {self.detalhe}" if self.detalhe else "")


@dataclass(frozen=True)
class Fumaca:
    pergunta: str
    espera_regex: str
    deve_negar: bool


@dataclass(frozen=True)
class Agente:
    nome: str
    descricao: str
    provider: str
    modelo: str
    memoria_ligada: bool
    perfil_usuario: bool
    vault_ligado: bool
    plataformas: tuple[str, ...]
    soul: str
    skills: dict[str, bytes] = field(default_factory=dict)  # caminho relativo a skills/ -> bytes
    fumaca: tuple[Fumaca, ...] = ()


@dataclass(frozen=True)
class Planta:
    agentes: tuple[Agente, ...]  # na ordem do casa.yaml (= ordem de aplicação)


# ---------- leitura da pasta ----------


class _Arquivos:
    """Arquivos permitidos da planta, por caminho relativo (posix); o resto vira erro."""

    def __init__(self) -> None:
        self.por_caminho: dict[str, Path] = {}
        self.pastas_de_agentes: set[str] = set()


_PADROES_PERMITIDOS = (
    re.compile(r"(casa\.yaml|README\.md)"),
    re.compile(r"agentes/[^/]+/(agente\.yaml|SOUL\.md|fumaca\.yaml)"),
    re.compile(r"agentes/[^/]+/skills/[^/]+/SKILL\.md"),
)


def _permitido(relativo: str) -> bool:
    if not any(p.fullmatch(relativo) for p in _PADROES_PERMITIDOS):
        return False
    partes = relativo.split("/")
    return not (len(partes) == 5 and not PADRAO_SKILL.fullmatch(partes[3]))


def _listar(pasta: Path, erros: list[Erro]) -> _Arquivos:
    achados = _Arquivos()
    for dirpath, dirnomes, arquivos in os.walk(pasta, followlinks=False):
        base = Path(dirpath)
        for nome in list(dirnomes):
            caminho = base / nome
            relativo = caminho.relative_to(pasta).as_posix()
            if caminho.is_symlink():
                erros.append(Erro("arquivo_nao_permitido", relativo, "link simbólico"))
                dirnomes.remove(nome)
            elif relativo.count("/") == 1 and relativo.startswith("agentes/"):
                achados.pastas_de_agentes.add(nome)
        for nome in arquivos:
            caminho = base / nome
            relativo = caminho.relative_to(pasta).as_posix()
            modo = caminho.lstat().st_mode
            if stat.S_ISLNK(modo):
                erros.append(Erro("arquivo_nao_permitido", relativo, "link simbólico"))
            elif not stat.S_ISREG(modo) or not _permitido(relativo):
                erros.append(Erro("arquivo_nao_permitido", relativo, "fora do layout da casa"))
            elif caminho.stat().st_size > LIMITE_ARQUIVO:
                erros.append(Erro("arquivo_grande", relativo, f"mais de {LIMITE_ARQUIVO // 1024} KB"))
            else:
                achados.por_caminho[relativo] = caminho
    return achados


def _ler_texto(arquivos: _Arquivos, relativo: str, erros: list[Erro]) -> str | None:
    caminho = arquivos.por_caminho.get(relativo)
    if caminho is None:
        return None
    try:
        return caminho.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        erros.append(Erro("codificacao", relativo, "arquivo ilegível ou fora de UTF-8"))
        return None


def _ler_yaml(arquivos: _Arquivos, relativo: str, erros: list[Erro]) -> Any:
    """Conteúdo YAML do arquivo; `_FALHOU` se ausente/ilegível (o erro já foi registrado)."""
    if relativo not in arquivos.por_caminho:
        erros.append(Erro("estrutura", relativo, "arquivo obrigatório ausente"))
        return _FALHOU
    texto = _ler_texto(arquivos, relativo, erros)
    if texto is None:
        return _FALHOU
    try:
        return carregar_yaml(texto)
    except yaml.YAMLError:
        erros.append(Erro("yaml_invalido", relativo, "YAML ilegível ou com chave duplicada"))
        return _FALHOU


def _mapa_fechado(
    valor: Any, permitidas: frozenset[str], onde: str, erros: list[Erro]
) -> dict[str, Any] | None:
    if not isinstance(valor, dict) or any(not isinstance(k, str) for k in valor):
        erros.append(Erro("esquema", onde, "deve ser um mapa com chaves de texto"))
        return None
    extras = sorted(str(k) for k in valor if k not in permitidas)
    if extras:
        erros.append(Erro("chave_desconhecida", onde, ", ".join(extras)))
        return None
    return valor


def _bool(mapa: dict[str, Any], chave: str, onde: str, erros: list[Erro], padrao: bool | None = None) -> bool:
    valor = mapa.get(chave, padrao)
    if not isinstance(valor, bool):
        erros.append(Erro("esquema", onde, f"{chave}: deve ser true ou false"))
        return False
    return valor


# ---------- casa.yaml ----------


def _ler_casa(arquivos: _Arquivos, erros: list[Erro]) -> list[str]:
    onde = "casa.yaml"
    dados = _ler_yaml(arquivos, onde, erros)
    if dados is _FALHOU:
        return []
    mapa = _mapa_fechado(dados, _CHAVES_CASA, onde, erros)
    if mapa is None:
        return []
    versao = mapa.get("versao")
    if isinstance(versao, bool) or versao != VERSAO_PLANTA:
        erros.append(Erro("esquema", onde, f"versao: deve ser {VERSAO_PLANTA}"))
    lista = mapa.get("agentes")
    if not isinstance(lista, list) or any(not isinstance(a, str) for a in lista):
        erros.append(Erro("esquema", onde, "agentes: deve ser uma lista de nomes"))
        return []
    nomes = [str(a) for a in lista]
    if len(set(nomes)) != len(nomes):
        erros.append(Erro("esquema", onde, "agentes: nomes repetidos"))
    saida: list[str] = []
    for nome in nomes:
        if not PADRAO_NOME.fullmatch(nome) or nome in NOMES_RESERVADOS:
            erros.append(Erro("nome_invalido", onde, "nome fora de [a-z][a-z0-9-]{2,30} ou reservado"))
        elif nome not in saida:
            saida.append(nome)
    return saida


# ---------- um agente ----------


def _texto(valor: Any, minimo: int, maximo: int) -> bool:
    return isinstance(valor, str) and minimo <= len(valor) <= maximo and not _CONTROLE.search(valor)


def _ler_agente_yaml(nome: str, arquivos: _Arquivos, erros: list[Erro]) -> dict[str, Any] | None:
    onde = f"agentes/{nome}/agente.yaml"
    dados = _ler_yaml(arquivos, onde, erros)
    if dados is _FALHOU:
        return None
    mapa = _mapa_fechado(dados, _CHAVES_AGENTE, onde, erros)
    if mapa is None:
        return None
    n = len(erros)
    faltando = [k for k in _OBRIGATORIAS_AGENTE if k not in mapa]
    if faltando:
        erros.append(Erro("esquema", onde, f"faltando: {', '.join(faltando)}"))
        return None
    if not isinstance(mapa["nome"], str) or not PADRAO_NOME.fullmatch(mapa["nome"]):
        erros.append(Erro("nome_invalido", onde, "nome fora de [a-z][a-z0-9-]{2,30}"))
    elif mapa["nome"] != nome:
        erros.append(Erro("nome_divergente", onde, "o nome deve ser igual ao da pasta"))
    if not _texto(mapa["descricao"], 1, 300):
        erros.append(Erro("esquema", onde, "descricao: texto de 1 a 300 caracteres, sem controle"))
    modelo = _mapa_fechado(mapa["modelo"], frozenset({"provider", "default"}), f"{onde}#modelo", erros)
    if modelo is not None:
        if modelo.get("provider") not in VARIAVEL_DA_CHAVE:
            erros.append(
                Erro("esquema", onde, f"modelo.provider: um de {', '.join(sorted(VARIAVEL_DA_CHAVE))}")
            )
        default = modelo.get("default")
        if not isinstance(default, str) or not _MODELO.fullmatch(default):
            erros.append(Erro("esquema", onde, "modelo.default: identificador de modelo inválido"))
    memoria = _mapa_fechado(
        mapa["memoria"], frozenset({"ligada", "perfil_usuario"}), f"{onde}#memoria", erros
    )
    if memoria is not None:
        _bool(memoria, "ligada", onde, erros)
        _bool(memoria, "perfil_usuario", onde, erros, padrao=False)
    if "vault" in mapa:
        vault = _mapa_fechado(mapa["vault"], frozenset({"ligado"}), f"{onde}#vault", erros)
        if vault is not None:
            _bool(vault, "ligado", onde, erros)
    _checar_plataformas(mapa.get("plataformas", []), onde, erros)
    if "toolsets" in mapa:
        _checar_toolsets(mapa["toolsets"], memoria, onde, erros)
    return mapa if len(erros) == n else None


def _checar_plataformas(valor: Any, onde: str, erros: list[Erro]) -> None:
    if (
        not isinstance(valor, list)
        or any(not isinstance(p, str) for p in valor)
        or len(set(valor)) != len(valor)
    ):
        erros.append(Erro("esquema", onde, "plataformas: lista de nomes sem repetição"))
        return
    desconhecidas = sorted(set(valor) - set(PLATAFORMAS_CONHECIDAS))
    if desconhecidas:
        erros.append(Erro("plataforma_desconhecida", onde, ", ".join(desconhecidas)))


def _checar_toolsets(valor: Any, memoria: dict[str, Any] | None, onde: str, erros: list[Erro]) -> None:
    """Toolsets declarados: só `mcp-broker` e `memory` (nunca `all`, `*`, `hermes-*`, composites, núcleo)."""
    if not isinstance(valor, list) or any(not isinstance(t, str) for t in valor):
        erros.append(Erro("esquema", onde, "toolsets: deve ser uma lista de nomes"))
        return
    proibidos = sorted({str(t) for t in valor} - TOOLSETS_PERMITIDOS)
    if proibidos:
        erros.append(Erro("toolset_proibido", onde, ", ".join(proibidos)))
        return
    com_memoria = memoria is not None and memoria.get("ligada") is True
    if TOOLSET_BROKER not in valor or (TOOLSET_MEMORIA in valor) != com_memoria:
        erros.append(
            Erro(
                "toolset_incoerente",
                onde,
                f"deve ser {TOOLSET_BROKER} (+ {TOOLSET_MEMORIA} se a memória estiver ligada)",
            )
        )


def _ler_fumaca(nome: str, arquivos: _Arquivos, erros: list[Erro]) -> tuple[Fumaca, ...] | None:
    onde = f"agentes/{nome}/fumaca.yaml"
    dados = _ler_yaml(arquivos, onde, erros)
    if dados is _FALHOU:
        return None
    if not isinstance(dados, list) or not 1 <= len(dados) <= MAX_FUMACA:
        erros.append(Erro("esquema", onde, f"deve ser uma lista de 1 a {MAX_FUMACA} testes"))
        return None
    n = len(erros)
    testes: list[Fumaca] = []
    for item in dados:
        mapa = _mapa_fechado(item, _CHAVES_FUMACA, onde, erros)
        if mapa is None:
            continue
        pergunta, regex = mapa.get("pergunta"), mapa.get("espera_regex")
        negar = mapa.get("deve_negar", False)
        if not _texto(pergunta, 1, 500) or not _texto(regex, 1, 200) or not isinstance(negar, bool):
            erros.append(Erro("esquema", onde, "pergunta (texto), espera_regex (texto) e deve_negar (bool)"))
            continue
        try:
            re.compile(str(regex))
        except re.error:
            erros.append(Erro("esquema", onde, "espera_regex não compila"))
            continue
        testes.append(Fumaca(str(pergunta), str(regex), negar))
    return tuple(testes) if len(erros) == n else None


def _ler_soul(nome: str, arquivos: _Arquivos, erros: list[Erro]) -> str | None:
    onde = f"agentes/{nome}/SOUL.md"
    if onde not in arquivos.por_caminho:
        erros.append(Erro("estrutura", onde, "arquivo obrigatório ausente"))
        return None
    texto = _ler_texto(arquivos, onde, erros)
    if texto is None:
        return None
    if len(texto.encode("utf-8")) > LIMITE_SOUL:
        erros.append(Erro("soul_grande", onde, f"mais de {LIMITE_SOUL // 1024} KB"))
    elif not texto.strip():
        erros.append(Erro("soul_vazia", onde))
    elif MARCA_BLOCO in texto:
        erros.append(Erro("soul_reservada", onde, "a marca do bloco fixo de segurança é reservada à casa"))
    else:
        return texto
    return None


def _ler_skills(nome: str, arquivos: _Arquivos, erros: list[Erro]) -> dict[str, bytes] | None:
    prefixo = f"agentes/{nome}/skills/"
    skills: dict[str, bytes] = {}
    n = len(erros)
    for relativo, caminho in sorted(arquivos.por_caminho.items()):
        if not relativo.startswith(prefixo):
            continue
        dados = caminho.read_bytes()
        if len(dados) > LIMITE_SKILL:
            erros.append(Erro("skill_grande", relativo, f"mais de {LIMITE_SKILL // 1024} KB"))
        skills[relativo[len(prefixo) :]] = dados
    if len(skills) > MAX_SKILLS:
        erros.append(Erro("esquema", f"agentes/{nome}/skills", f"no máximo {MAX_SKILLS} skills"))
    return skills if len(erros) == n else None


def _checar_politica_do_agente(raiz: Path, nome: str, vault_ligado: bool, erros: list[Erro]) -> None:
    caminho = raiz / PASTA_POLITICAS / f"{nome}.yaml"
    onde = f"{PASTA_POLITICAS}/{nome}.yaml"
    if not caminho.is_file() and not caminho.is_symlink():
        erros.append(Erro("politica_faltando", onde, "todo agente da casa precisa de política"))
        return
    if caminho.is_symlink():
        erros.append(Erro("politica_invalida", onde, "link simbólico"))
        return
    try:
        resumo = checar_politica(caminho)
    except PoliticaInvalida as e:
        erros.append(Erro("politica_invalida", onde, str(e)))
        return
    if vault_ligado and not (resumo.tem_vault and FERRAMENTAS_VAULT & set(resumo.ferramentas)):
        erros.append(
            Erro("vault_sem_politica", onde, "vault ligado exige ferramentas vault_* e a chave vault")
        )


def _carregar_agente(raiz: Path, nome: str, arquivos: _Arquivos, erros: list[Erro]) -> Agente | None:
    n = len(erros)
    mapa = _ler_agente_yaml(nome, arquivos, erros)
    soul = _ler_soul(nome, arquivos, erros)
    fumaca = _ler_fumaca(nome, arquivos, erros)
    skills = _ler_skills(nome, arquivos, erros)
    vault_ligado = bool(mapa and isinstance(mapa.get("vault"), dict) and mapa["vault"].get("ligado") is True)
    _checar_politica_do_agente(raiz, nome, vault_ligado, erros)
    if len(erros) != n or mapa is None or soul is None or fumaca is None or skills is None:
        return None
    return Agente(
        nome=nome,
        descricao=mapa["descricao"],
        provider=mapa["modelo"]["provider"],
        modelo=mapa["modelo"]["default"],
        memoria_ligada=mapa["memoria"]["ligada"],
        perfil_usuario=mapa["memoria"].get("perfil_usuario", False),
        vault_ligado=vault_ligado,
        plataformas=tuple(mapa.get("plataformas", [])),
        soul=soul,
        skills=skills,
        fumaca=fumaca,
    )


# ---------- entrada ----------


def _varredura_da_planta(arquivos: _Arquivos, erros: list[Erro]) -> None:
    """Segredos e PII em TODO arquivo da planta (não só a SOUL)."""
    for relativo in sorted(arquivos.por_caminho):
        texto = _ler_texto(arquivos, relativo, erros)
        if texto is None:
            continue
        por_linha: dict[int, list[str]] = {}
        for numero, regra in varrer(texto):
            por_linha.setdefault(numero, []).append(regra)
        if por_linha:
            resumo = "; ".join(
                f"linha {n}: {', '.join(sorted(set(r)))}" for n, r in list(por_linha.items())[:5]
            )
            erros.append(Erro("segredo", f"{PASTA_PLANTA}/{relativo}", resumo))


def _politicas_orfas(raiz: Path, nomes: set[str], erros: list[Erro]) -> None:
    pasta = raiz / PASTA_POLITICAS
    if not pasta.is_dir():
        return
    for arquivo in sorted(pasta.glob("*.yaml")):
        if arquivo.stem not in nomes:
            erros.append(
                Erro("politica_orfa", f"{PASTA_POLITICAS}/{arquivo.name}", "política sem agente no casa.yaml")
            )


def carregar_planta(raiz: Path) -> tuple[Planta, list[Erro]]:
    """Lê e confere a planta. A `Planta` só traz agentes sem nenhum erro; use `validar` para o veredito."""
    erros: list[Erro] = []
    pasta = Path(raiz) / PASTA_PLANTA
    if not pasta.is_dir():
        return Planta(()), [Erro("estrutura", PASTA_PLANTA, "pasta da planta ausente")]
    arquivos = _listar(pasta, erros)
    nomes = _ler_casa(arquivos, erros)
    _varredura_da_planta(arquivos, erros)
    for pasta_de_agente in sorted(arquivos.pastas_de_agentes - set(nomes)):
        erros.append(Erro("agente_fora_do_casa", f"agentes/{pasta_de_agente}", "pasta fora do casa.yaml"))
    agentes: list[Agente] = []
    for nome in nomes:
        if nome not in arquivos.pastas_de_agentes:
            erros.append(Erro("agente_sem_pasta", f"agentes/{nome}", "listado no casa.yaml, sem pasta"))
            _checar_politica_do_agente(Path(raiz), nome, False, erros)
            continue
        agente = _carregar_agente(Path(raiz), nome, arquivos, erros)
        if agente is not None:
            agentes.append(agente)
    _politicas_orfas(Path(raiz), set(nomes), erros)
    return Planta(tuple(agentes)), list(
        dict.fromkeys(erros)
    )  # sem repetidos (o arquivo pode ser lido 2 vezes)


def validar(raiz: Path) -> list[Erro]:
    """Todos os erros da planta em `raiz` (lista vazia = válida)."""
    return carregar_planta(raiz)[1]
