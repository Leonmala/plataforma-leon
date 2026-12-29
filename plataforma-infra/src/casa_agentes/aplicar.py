"""Aplicador: escreve/atualiza `profiles/<nome>/` da casa a partir da planta validada.

Como o Hermes 1.0.5 trata perfis (conferido no código dele):
- `hermes profile create` cria as pastas de `PASTAS_DO_PERFIL`, um `.env` com cabeçalho (0600), `SOUL.md`,
  `config.yaml` e, opcionalmente, `profile.yaml`. Um diretório em `profiles/<nome>/` é perfil quando tem ao
  menos um arquivo de identidade (config.yaml, .env, SOUL.md, profile.yaml, auth.json ou state.db); por isso
  escrever direto equivale a criar.
- Se o gateway precisa de reconcile/reinício para servir um perfil novo NÃO foi confirmado no código: é da
  Peça 2 (gestor), que espera antes da fumaça. O aplicador não sinaliza nada ao gateway.

Regras do aplicador:
- só abre os arquivos da lista (config.yaml, .env, SOUL.md, profile.yaml, casa-gerido, desativado e
  skills/casa); nunca memories/, sessions/, state.db*, logs/, cron/;
- no config.yaml muda só as chaves que a casa controla e preserva o resto;
- valida e lê tudo ANTES de escrever (um agente com problema não fica pela metade);
- idempotente: não reescreve arquivo cujo conteúdo já é o desejado;
- nunca imprime nem registra segredo.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from casa_agentes.constantes import (
    ARQ_BOT_TELEGRAM,
    ARQ_CHAVE_LLM,
    ARQ_DONO_TELEGRAM,
    AVISO_SEM_DONO,
    AVISO_SEM_TOKEN,
    BLOCO_SEGURANCA,
    CABECALHO_ENV,
    CHAVES_PROIBIDAS_NO_ENV,
    CONFIG_VERSAO,
    DIR_TOKENS,
    PADRAO_BOT_TELEGRAM,
    PADRAO_ID_TELEGRAM,
    PASTAS_DO_PERFIL,
    PLATAFORMAS_CONHECIDAS,
    PREFIXO_OAUTH_ANTHROPIC,
    PREFIXOS_PROIBIDOS_NO_ENV,
    TOOLSET_BROKER,
    TOOLSET_MEMORIA,
    TOOLSETS_NUCLEO,
    URL_BROKER,
    VARIAVEIS_ANTHROPIC,
    VARIAVEL_DA_CHAVE,
    VARIAVEL_DO_BROKER,
    VARIAVEL_OAUTH_ANTHROPIC,
    VARIAVEL_TELEGRAM_BOT,
    VARIAVEL_TELEGRAM_DONO,
)
from casa_agentes.validar import Agente, Erro, carregar_planta

_SHA = re.compile(r"[0-9a-f]{40}")
_SEGREDO = re.compile(r"[A-Za-z0-9._~+/=:@-]{1,4096}")
_ATRIBUICAO = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
_LIMITE_SEGREDO = 8192
MARCADOR_GERIDO = "casa-gerido"
MARCADOR_DESATIVADO = "desativado"
_TEXTO_MARCADOR = (
    "Perfil gerido pelo repositório (planta da casa). Não edite à mão: a próxima aplicação sobrescreve.\n"
)
_CABECALHO_CONFIG = "# Gerado pelo aplicador da casa. As chaves da casa são sobrescritas a cada aplicação.\n"
# Arquivos de identidade/controle que o aplicador pode abrir ou trocar (links simbólicos aqui = recusa).
_ARQUIVOS_DO_PERFIL = ("config.yaml", ".env", "SOUL.md", "profile.yaml", MARCADOR_GERIDO, MARCADOR_DESATIVADO)


class PlantaInvalida(Exception):
    """A planta não passou no validador: nada foi escrito."""

    def __init__(self, erros: list[Erro]) -> None:
        super().__init__(f"{len(erros)} erro(s) na planta")
        self.erros = erros


class _ErroAplicacao(Exception):
    """Falha de um agente; o código é enumerado e nunca traz conteúdo."""

    def __init__(self, codigo: str) -> None:
        super().__init__(codigo)
        self.codigo = codigo


@dataclass(frozen=True)
class ResultadoAgente:
    nome: str
    ok: bool
    erro_curto: (
        str  # código enumerado (config_ilegivel, perfil_com_link, segredo_invalido, erro_escrita) ou ""
    )
    ativo: bool
    avisos: tuple[str, ...] = ()  # códigos que não são falha (telegram_sem_dono, telegram_sem_token)


@dataclass(frozen=True)
class ResultadoAplicacao:
    commit: str
    quando: str
    agentes: tuple[ResultadoAgente, ...]

    @property
    def ok(self) -> bool:
        return all(a.ok for a in self.agentes)


# ---------- escrita segura ----------


def _escrever(caminho: Path, dados: bytes, modo: int) -> bool:
    """Grava por arquivo temporário + rename. Não reescreve conteúdo igual. Devolve se mudou."""
    if caminho.is_symlink():
        raise _ErroAplicacao("perfil_com_link")
    if caminho.is_file():
        if caminho.read_bytes() == dados:
            if stat.S_IMODE(caminho.stat().st_mode) != modo:
                caminho.chmod(modo)
            return False
    tmp = caminho.with_name(f".{caminho.name}.casa-tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, modo)
        with os.fdopen(fd, "wb") as saida:
            saida.write(dados)
        os.chmod(tmp, modo)
        os.replace(tmp, caminho)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def _yaml_para_bytes(dados: dict[str, Any], cabecalho: str = "") -> bytes:
    return (
        cabecalho + yaml.safe_dump(dados, sort_keys=False, allow_unicode=True, default_flow_style=False)
    ).encode()


def _ler_mapa(caminho: Path) -> dict[str, Any]:
    """YAML do perfil como mapa (vazio se não existe). Ilegível ou não-mapa: `config_ilegivel`."""
    if caminho.is_symlink():
        raise _ErroAplicacao("perfil_com_link")
    if not caminho.is_file():
        return {}
    try:
        dados = yaml.safe_load(caminho.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise _ErroAplicacao("config_ilegivel") from e
    if dados is None:
        return {}
    if not isinstance(dados, dict):
        raise _ErroAplicacao("config_ilegivel")
    return {str(k): v for k, v in dados.items()}


def _mapa_ou_vazio(valor: Any) -> dict[str, Any]:
    return {str(k): v for k, v in valor.items()} if isinstance(valor, dict) else {}


# ---------- segredos ----------


def _variavel_da_chave(provider: str, chave: str) -> str:
    """Variável do .env para a chave do LLM; token OAuth da Anthropic vai para ANTHROPIC_TOKEN."""
    if provider == "anthropic" and chave.startswith(PREFIXO_OAUTH_ANTHROPIC):
        return VARIAVEL_OAUTH_ANTHROPIC
    return VARIAVEL_DA_CHAVE[provider]


def _ler_segredo(caminho: Path, formato: re.Pattern[str] = _SEGREDO) -> str | None:
    """Segredo de um arquivo do diretório de segredos; ausente/vazio = None. Link ou formato ruim: recusa."""
    if caminho.is_symlink():
        raise _ErroAplicacao("segredo_invalido")
    if not caminho.is_file():
        return None
    try:
        bruto = caminho.read_bytes()
        texto = bruto.decode("utf-8").strip() if len(bruto) <= _LIMITE_SEGREDO else None
    except (OSError, UnicodeDecodeError) as e:
        raise _ErroAplicacao("segredo_invalido") from e
    if texto is None or (texto and not formato.fullmatch(texto)):
        raise _ErroAplicacao("segredo_invalido")
    return texto or None


def _proibida_no_env(chave: str) -> bool:
    return chave in CHAVES_PROIBIDAS_NO_ENV or chave.startswith(PREFIXOS_PROIBIDOS_NO_ENV)


def _valores_do_env(texto: str | None) -> dict[str, str]:
    """Chave -> valor das linhas `CHAVE=valor` (última vence); só para decidir, nunca é impresso."""
    valores: dict[str, str] = {}
    for linha in (texto or "").splitlines():
        achado = _ATRIBUICAO.match(linha)
        if achado:
            valores[achado.group(1)] = linha.split("=", 1)[1].strip()
    return valores


def _mesclar_env(atual: str | None, novos: dict[str, str], remover: frozenset[str] = frozenset()) -> str:
    """Troca/acrescenta as chaves de `novos`, tira as de `remover` e as proibidas; o resto fica como está."""
    saida: list[str] = []
    vistos: set[str] = set()
    for linha in (CABECALHO_ENV if atual is None else atual).splitlines():
        achado = _ATRIBUICAO.match(linha)
        chave = achado.group(1) if achado else ""
        if chave and (chave in remover or _proibida_no_env(chave)):
            continue
        if chave in novos:
            if chave not in vistos:  # a repetição da mesma chave é descartada
                saida.append(f"{chave}={novos[chave]}")
                vistos.add(chave)
        else:
            saida.append(linha)
    saida.extend(f"{k}={v}" for k, v in novos.items() if k not in vistos)
    return "\n".join(saida) + "\n"


# ---------- config.yaml ----------


def _plataformas_do_config(config: dict[str, Any]) -> list[str]:
    """Toda plataforma conhecida + as que já estão no config (também normalizadas, como o Hermes)."""
    chaves: set[str] = set(PLATAFORMAS_CONHECIDAS)
    for secao in ("platform_toolsets", "platforms"):
        for chave in _mapa_ou_vazio(config.get(secao)):
            chaves.add(chave)
            chaves.add(chave.strip().lower())
    chaves.discard("")
    return sorted(chaves)


def _montar_config(
    existente: dict[str, Any], agente: Agente | None, ligadas: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Config do perfil: só as chaves da casa são trocadas; `agente=None` desativa o perfil.

    `ligadas` = plataformas pedidas pelo agente que de fato podem ligar (telegram só com token E dono).
    """
    cfg = dict(existente)
    cfg.setdefault("_config_version", CONFIG_VERSAO)
    ativo = agente is not None
    toolsets = [TOOLSET_BROKER] + ([TOOLSET_MEMORIA] if agente is not None and agente.memoria_ligada else [])
    liberados = toolsets if ativo else []
    cfg["platform_toolsets"] = {p: list(liberados) for p in _plataformas_do_config(existente)}
    desligados = list(TOOLSETS_NUCLEO) + (
        [] if agente is not None and agente.memoria_ligada else [TOOLSET_MEMORIA]
    )
    cfg["agent"] = {**_mapa_ou_vazio(existente.get("agent")), "disabled_toolsets": sorted(desligados)}
    plataformas = _mapa_ou_vazio(existente.get("platforms"))
    pedidas = set(agente.plataformas) if agente is not None else set()
    if plataformas or pedidas:
        novas = {k: {**_mapa_ou_vazio(v), "enabled": k in ligadas} for k, v in plataformas.items()}
        for nome in sorted(pedidas - set(novas)):
            novas[nome] = {"enabled": nome in ligadas}
        cfg["platforms"] = novas
    if agente is not None:
        cfg["model"] = {"provider": agente.provider, "default": agente.modelo}
        # só o broker: um servidor MCP alheio no config ficaria a uma mudança do Hermes de virar ferramenta
        cfg["mcp_servers"] = {
            "broker": {"url": URL_BROKER, "headers": {"Authorization": f"Bearer ${{{VARIAVEL_DO_BROKER}}}"}},
        }
        cfg["memory"] = {
            **_mapa_ou_vazio(existente.get("memory")),
            "memory_enabled": agente.memoria_ligada,
            "user_profile_enabled": agente.perfil_usuario,
        }
        cfg["plugins"] = {**_mapa_ou_vazio(existente.get("plugins")), "enabled": []}
    return cfg


# ---------- skills ----------


def _ler_arvore(pasta: Path) -> dict[str, bytes] | None:
    """Conteúdo de `skills/casa` (None se não é um diretório comum ou tem link simbólico)."""
    if pasta.is_symlink() or not pasta.is_dir():
        return None
    arvore: dict[str, bytes] = {}
    for dirpath, dirnomes, arquivos in os.walk(pasta, followlinks=False):
        base = Path(dirpath)
        if any((base / d).is_symlink() for d in dirnomes):
            return None
        for nome in arquivos:
            caminho = base / nome
            if caminho.is_symlink():
                return None
            arvore[caminho.relative_to(pasta).as_posix()] = caminho.read_bytes()
    return arvore


def _remover(caminho: Path) -> None:
    if caminho.is_symlink() or caminho.is_file():
        caminho.unlink()
    elif caminho.is_dir():
        shutil.rmtree(caminho)


def _substituir_skills(perfil: Path, skills: dict[str, bytes]) -> None:
    """`skills/casa/` passa a ser exatamente a planta (substituição por inteiro, com troca por rename)."""
    pasta = perfil / "skills" / "casa"
    if _ler_arvore(pasta) == skills and (skills or not pasta.exists()):
        return
    if not skills:
        _remover(pasta)
        return
    novo, velho = pasta.with_name(".casa-novo"), pasta.with_name(".casa-velho")
    _remover(novo)
    _remover(velho)
    for relativo, dados in skills.items():
        alvo = novo / relativo
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_bytes(dados)
    if pasta.exists() or pasta.is_symlink():
        os.replace(pasta, velho)
    os.replace(novo, pasta)
    _remover(velho)  # se era link, só o link some (o alvo nunca é apagado)


# ---------- um perfil ----------


def _checar_perfil(casa_home: Path, perfil: Path) -> None:
    """Recusa links simbólicos no caminho do perfil e nos arquivos que o aplicador troca."""
    if (casa_home / "profiles").is_symlink() or perfil.is_symlink():
        raise _ErroAplicacao("perfil_com_link")
    for nome in _ARQUIVOS_DO_PERFIL:
        if (perfil / nome).is_symlink():
            raise _ErroAplicacao("perfil_com_link")


def _criar_pastas(perfil: Path) -> None:
    perfil.mkdir(parents=True, exist_ok=True)
    for sub in PASTAS_DO_PERFIL:
        (perfil / sub).mkdir(exist_ok=True)


def _env_atual(caminho: Path) -> str | None:
    """Texto do .env do perfil (None se não existe; ilegível = `config_ilegivel`)."""
    if caminho.is_symlink():
        raise _ErroAplicacao("perfil_com_link")
    if not caminho.is_file():
        return None
    try:
        return caminho.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise _ErroAplicacao("config_ilegivel") from e


def _valido(valor: str | None, formato: re.Pattern[str]) -> str | None:
    return valor if valor and formato.fullmatch(valor) else None


def _decidir_telegram(
    agente: Agente, segredos: Path | None, atual: str | None
) -> tuple[bool, dict[str, str], tuple[str, ...]]:
    """(ligado, variáveis a gravar, avisos). Só liga com token do bot E dono (um único ID); senão não liga.

    Sem arquivo novo em `segredos`, vale o que já está no .env do perfil (se tiver o formato certo).
    """
    if "telegram" not in agente.plataformas:
        return False, {}, ()
    guardado = _valores_do_env(atual)
    token = _valido(guardado.get(VARIAVEL_TELEGRAM_BOT), PADRAO_BOT_TELEGRAM)
    dono = _valido(guardado.get(VARIAVEL_TELEGRAM_DONO), PADRAO_ID_TELEGRAM)
    if segredos is not None:
        token = _ler_segredo(segredos / agente.nome / ARQ_BOT_TELEGRAM, PADRAO_BOT_TELEGRAM) or token
        dono = _ler_segredo(segredos / ARQ_DONO_TELEGRAM, PADRAO_ID_TELEGRAM) or dono
    avisos = (AVISO_SEM_TOKEN,) * (token is None) + (AVISO_SEM_DONO,) * (dono is None)
    if token is None or dono is None:
        return False, {}, avisos
    return True, {VARIAVEL_TELEGRAM_BOT: token, VARIAVEL_TELEGRAM_DONO: dono}, ()


def _aplicar_agente(agente: Agente, casa_home: Path, segredos: Path | None) -> tuple[str, ...]:
    """Aplica um agente e devolve os avisos (telegram_sem_dono / telegram_sem_token)."""
    perfil = casa_home / "profiles" / agente.nome
    _checar_perfil(casa_home, perfil)
    # 1) ler e validar tudo; nenhuma escrita antes disto
    existente = _ler_mapa(perfil / "config.yaml")
    meta = _ler_mapa(perfil / "profile.yaml")
    meta.update({"description": agente.descricao, "description_auto": False})
    atual = _env_atual(perfil / ".env")
    novos_env: dict[str, str] = {}
    remover_chave: frozenset[str] = frozenset()
    if segredos is not None:
        chave = _ler_segredo(segredos / ARQ_CHAVE_LLM)
        token = _ler_segredo(segredos / DIR_TOKENS / agente.nome)
        if chave is not None:
            variavel = _variavel_da_chave(agente.provider, chave)
            novos_env[variavel] = chave
            # a outra variável da Anthropic sai: as duas juntas deixariam o Hermes escolher a errada
            if agente.provider == "anthropic":
                remover_chave = frozenset(VARIAVEIS_ANTHROPIC - {variavel})
        if token is not None:
            novos_env[VARIAVEL_DO_BROKER] = token
    telegram_ligado, vars_telegram, avisos = _decidir_telegram(agente, segredos, atual)
    novos_env.update(vars_telegram)
    # telegram não ligado: as duas variáveis saem do .env (sem elas o gateway não sobe o bot)
    remover = frozenset() if telegram_ligado else frozenset({VARIAVEL_TELEGRAM_BOT, VARIAVEL_TELEGRAM_DONO})
    remover = remover | remover_chave
    ligadas = frozenset(p for p in agente.plataformas if p != "telegram" or telegram_ligado)
    config = _montar_config(existente, agente, ligadas)
    # 2) escrever
    _criar_pastas(perfil)
    soul = agente.soul.rstrip() + BLOCO_SEGURANCA
    _escrever(perfil / "SOUL.md", soul.encode(), 0o644)
    _escrever(perfil / "profile.yaml", _yaml_para_bytes(meta), 0o644)
    _escrever(perfil / "config.yaml", _yaml_para_bytes(config, _CABECALHO_CONFIG), 0o600)
    _substituir_skills(perfil, agente.skills)
    _escrever(perfil / MARCADOR_GERIDO, _TEXTO_MARCADOR.encode(), 0o644)
    (perfil / MARCADOR_DESATIVADO).unlink(missing_ok=True)
    _gravar_env(perfil / ".env", atual, novos_env, remover)
    return avisos


def _gravar_env(caminho: Path, atual: str | None, novos: dict[str, str], remover: frozenset[str]) -> None:
    """Grava o .env (0600): troca só as chaves da casa, tira as proibidas/`remover`, preserva o resto."""
    if atual is None and not novos:
        _escrever(caminho, CABECALHO_ENV.encode(), 0o600)  # só cria, como o `profile create`
        return
    _escrever(caminho, _mesclar_env(atual, novos, remover).encode(), 0o600)


def _desativar_perfil(casa_home: Path, nome: str) -> None:
    """Todas as plataformas sem toolset + marca `desativado`; os dados (memória, sessões, SOUL) ficam."""
    perfil = casa_home / "profiles" / nome
    _checar_perfil(casa_home, perfil)
    config = _montar_config(_ler_mapa(perfil / "config.yaml"), None)
    atual = _env_atual(perfil / ".env")
    _escrever(perfil / "config.yaml", _yaml_para_bytes(config, _CABECALHO_CONFIG), 0o600)
    _escrever(
        perfil / MARCADOR_DESATIVADO, b"Agente fora do casa.yaml: desativado; dados preservados.\n", 0o644
    )
    if atual is not None:  # o bot do Telegram para junto (sem token e sem dono no .env)
        _gravar_env(perfil / ".env", atual, {}, frozenset({VARIAVEL_TELEGRAM_BOT, VARIAVEL_TELEGRAM_DONO}))


def _perfis_gerenciados(casa_home: Path) -> list[str]:
    """Perfis marcados pela casa (`casa-gerido`); perfis criados à mão por outro meio nunca são tocados."""
    pasta = casa_home / "profiles"
    if pasta.is_symlink() or not pasta.is_dir():
        return []
    return sorted(
        d.name
        for d in pasta.iterdir()
        if d.is_dir() and not d.is_symlink() and (d / MARCADOR_GERIDO).is_file()
    )


# ---------- commit e estado ----------


def _ler_commit(repo: Path) -> str:
    """SHA do HEAD lido direto de `.git` (sem chamar o git); `desconhecido` se não der."""
    try:
        git = repo / ".git"
        if git.is_file():
            apontador = git.read_text(encoding="utf-8").strip()
            if not apontador.startswith("gitdir:"):
                return "desconhecido"
            gitdir = (repo / apontador.removeprefix("gitdir:").strip()).resolve()
        elif git.is_dir():
            gitdir = git
        else:
            return "desconhecido"
        head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if _SHA.fullmatch(head):
            return head
        if not head.startswith("ref: ") or ".." in head:
            return "desconhecido"
        ref = head.removeprefix("ref: ").strip()
        comum = gitdir
        if (gitdir / "commondir").is_file():
            comum = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
        for base in (gitdir, comum):
            if (base / ref).is_file():
                sha = (base / ref).read_text(encoding="utf-8").strip()
                if _SHA.fullmatch(sha):
                    return sha
        if (comum / "packed-refs").is_file():
            for linha in (comum / "packed-refs").read_text(encoding="utf-8").splitlines():
                partes = linha.split()
                if len(partes) == 2 and partes[1] == ref and _SHA.fullmatch(partes[0]):
                    return partes[0]
    except (OSError, UnicodeDecodeError):
        return "desconhecido"
    return "desconhecido"


def _registrar(estado: Path, commit: str, quando: str, agentes: list[ResultadoAgente]) -> None:
    registro = {
        "commit": commit,
        "quando": quando,
        "agentes": [
            {
                "nome": a.nome,
                "ok": a.ok,
                "erro_curto": a.erro_curto,
                "ativo": a.ativo,
                "avisos": list(a.avisos),
            }
            for a in agentes
        ],
    }
    estado.mkdir(parents=True, exist_ok=True)
    _escrever(
        estado / "aplicado.json", (json.dumps(registro, ensure_ascii=False, indent=2) + "\n").encode(), 0o644
    )


# ---------- entrada ----------


def aplicar(
    repo: Path,
    casa_home: Path,
    estado: Path,
    segredos: Path | None = None,
    commit: str | None = None,
    agora: Callable[[], datetime] | None = None,
) -> ResultadoAplicacao:
    """Aplica a planta de `repo` em `casa_home/profiles/` e registra `estado/aplicado.json`.

    Planta inválida: levanta `PlantaInvalida` sem escrever nada (a versão anterior continua valendo).
    Falha de um agente: registrada no resultado (`erro_curto` enumerado); os demais seguem.
    """
    repo, casa_home, estado = Path(repo), Path(casa_home), Path(estado)
    if commit is not None and not _SHA.fullmatch(commit):
        raise ValueError("commit deve ser um SHA hexadecimal minúsculo de 40 caracteres")
    planta, erros = carregar_planta(repo)
    if erros:
        raise PlantaInvalida(erros)
    sha = commit or _ler_commit(repo)
    quando = (agora or (lambda: datetime.now(UTC)))().astimezone(UTC).isoformat(timespec="seconds")
    resultados: list[ResultadoAgente] = []
    for agente in planta.agentes:
        try:
            avisos = _aplicar_agente(agente, casa_home, segredos)
            resultados.append(ResultadoAgente(agente.nome, True, "", True, avisos))
        except _ErroAplicacao as e:
            resultados.append(ResultadoAgente(agente.nome, False, e.codigo, True))
        except OSError:
            resultados.append(ResultadoAgente(agente.nome, False, "erro_escrita", True))
    na_planta = {a.nome for a in planta.agentes}
    for nome in _perfis_gerenciados(casa_home):
        if nome in na_planta:
            continue
        try:
            _desativar_perfil(casa_home, nome)
            resultados.append(ResultadoAgente(nome, True, "", False))
        except _ErroAplicacao as e:
            resultados.append(ResultadoAgente(nome, False, e.codigo, False))
        except OSError:
            resultados.append(ResultadoAgente(nome, False, "erro_escrita", False))
    _registrar(estado, sha, quando, resultados)
    return ResultadoAplicacao(sha, quando, tuple(resultados))
