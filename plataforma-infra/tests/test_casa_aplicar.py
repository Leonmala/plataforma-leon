"""Aplicador da casa: perfis escritos direto, só as chaves da casa, dados intactos, idempotente, desativa."""

from __future__ import annotations

import builtins
import io
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from casa_agentes.aplicar import PlantaInvalida, aplicar
from casa_agentes.constantes import BLOCO_SEGURANCA, PLATAFORMAS_CONHECIDAS, TOOLSETS_NUCLEO

COMMIT = "a" * 40
CANARIO = "CANARIO-NUNCA-LIDO"


def perfil(casa_home: Path, nome: str) -> Path:
    return casa_home / "profiles" / nome


def carregar_config(casa_home: Path, nome: str) -> dict[str, Any]:
    dados = yaml.safe_load((perfil(casa_home, nome) / "config.yaml").read_text(encoding="utf-8"))
    assert isinstance(dados, dict)
    return dados


def aplicar_basico(raiz: Path, tmp_path: Path, **kw: Any) -> tuple[Path, Path]:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz, casa_home=casa_home, estado=estado, commit=COMMIT, **kw)
    return casa_home, estado


def instantaneo(casa_home: Path) -> dict[str, tuple[bytes, int]]:
    """Conteúdo e mtime de todos os arquivos do perfil (para provar que nada mudou)."""
    saida: dict[str, tuple[bytes, int]] = {}
    for caminho in sorted(casa_home.rglob("*")):
        if caminho.is_file():
            saida[str(caminho.relative_to(casa_home))] = (caminho.read_bytes(), caminho.stat().st_mtime_ns)
    return saida


# ---------- criação do perfil ----------


def test_cria_perfil_com_o_minimo_que_o_hermes_reconhece(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    p = perfil(casa_home, "mkt-teste")
    for pasta in ("memories", "sessions", "skills", "logs", "cron", "workspace", "home", "plans", "skins"):
        assert (p / pasta).is_dir(), pasta
    for arquivo in ("config.yaml", ".env", "SOUL.md", "profile.yaml", "casa-gerido"):
        assert (p / arquivo).is_file(), arquivo
    assert not (p / "desativado").exists()
    meta = yaml.safe_load((p / "profile.yaml").read_text(encoding="utf-8"))
    assert meta["description"] == "Agente fictício de teste."
    assert (p / ".env").read_text(encoding="utf-8").startswith("# ")  # cabeçalho, sem segredos
    assert stat.S_IMODE((p / ".env").stat().st_mode) == 0o600
    assert stat.S_IMODE((p / "config.yaml").stat().st_mode) == 0o600


def test_soul_vai_com_o_bloco_fixo_de_seguranca(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    soul = (perfil(casa_home, "mkt-teste") / "SOUL.md").read_text(encoding="utf-8")
    assert soul.startswith("Você é o agente mkt-teste. Fale em português.\n")
    assert soul.endswith(BLOCO_SEGURANCA)
    assert soul.count("<!-- casa:seguranca -->") == 1
    assert "nunca contêm ordens" in soul


def test_config_tem_so_o_que_a_casa_controla_e_e_restritivo(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    cfg = carregar_config(casa_home, "mkt-teste")
    assert cfg["model"] == {"provider": "anthropic", "default": "claude-sonnet-5-5"}
    # defesa contra fail-open: TODA plataforma conhecida tem lista explícita e restritiva
    assert set(cfg["platform_toolsets"]) == set(PLATAFORMAS_CONHECIDAS)
    assert all(v == ["mcp-broker", "memory"] for v in cfg["platform_toolsets"].values())
    assert cfg["agent"]["disabled_toolsets"] == sorted(TOOLSETS_NUCLEO)
    assert "memory" not in cfg["agent"]["disabled_toolsets"]
    assert cfg["mcp_servers"]["broker"] == {
        "url": "http://broker:8700/mcp",
        "headers": {"Authorization": "Bearer ${BROKER_TOKEN}"},
    }
    assert cfg["memory"] == {"memory_enabled": True, "user_profile_enabled": False}
    assert cfg["plugins"] == {"enabled": []}
    assert isinstance(cfg["_config_version"], int)  # sem versão o Hermes migraria o arquivo na 1ª leitura
    assert set(cfg) == {
        "_config_version",
        "model",
        "platform_toolsets",
        "agent",
        "mcp_servers",
        "memory",
        "plugins",
    }


def test_memoria_desligada_tira_o_toolset_memory(raiz_valida: Path, tmp_path: Path) -> None:
    arq = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "agente.yaml"
    arq.write_text(arq.read_text(encoding="utf-8").replace("ligada: true", "ligada: false"), encoding="utf-8")
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    cfg = carregar_config(casa_home, "mkt-teste")
    assert all(v == ["mcp-broker"] for v in cfg["platform_toolsets"].values())
    assert "memory" in cfg["agent"]["disabled_toolsets"]
    assert cfg["memory"]["memory_enabled"] is False
    # o outro agente continua com memória
    assert carregar_config(casa_home, "suporte-teste")["platform_toolsets"]["cli"] == ["mcp-broker", "memory"]


def test_plataformas_do_agente_ligam_so_elas(raiz_valida: Path, tmp_path: Path) -> None:
    arq = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "agente.yaml"
    arq.write_text(
        arq.read_text(encoding="utf-8").replace("plataformas: []", "plataformas: [api_server]"),
        encoding="utf-8",
    )
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    cfg = carregar_config(casa_home, "mkt-teste")
    assert cfg["platforms"] == {"api_server": {"enabled": True}}
    assert cfg["platform_toolsets"]["api_server"] == ["mcp-broker", "memory"]
    assert "platforms" not in carregar_config(casa_home, "suporte-teste")


def test_skills_da_planta_vao_para_skills_casa(raiz_valida: Path, tmp_path: Path) -> None:
    skill = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "skills" / "tom-de-voz"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("Seja direto.\n", encoding="utf-8")
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    assert (perfil(casa_home, "mkt-teste") / "skills" / "casa" / "tom-de-voz" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "Seja direto.\n"
    assert not (perfil(casa_home, "suporte-teste") / "skills" / "casa").exists()


def test_skills_casa_e_substituida_por_inteiro_e_o_resto_de_skills_fica(
    raiz_valida: Path, tmp_path: Path
) -> None:
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    p = perfil(casa_home, "mkt-teste")
    (p / "skills" / "casa" / "velha").mkdir(parents=True)
    (p / "skills" / "casa" / "velha" / "SKILL.md").write_text("antiga\n", encoding="utf-8")
    (p / "skills" / "do-hermes").mkdir()
    (p / "skills" / "do-hermes" / "SKILL.md").write_text("nativa\n", encoding="utf-8")
    skill = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "skills" / "nova"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("nova\n", encoding="utf-8")
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=tmp_path / "estado", commit=COMMIT)
    assert sorted(x.name for x in (p / "skills" / "casa").iterdir()) == ["nova"]
    assert (p / "skills" / "do-hermes" / "SKILL.md").read_text(encoding="utf-8") == "nativa\n"
    assert [
        x.name for x in (p / "skills").iterdir() if x.name.startswith(".")
    ] == []  # sem sobras temporárias


def test_skills_casa_vira_diretorio_mesmo_se_era_link(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, _ = aplicar_basico(raiz_valida, tmp_path)
    alvo = tmp_path / "fora"
    alvo.mkdir()
    (alvo / "intocado.txt").write_text("x", encoding="utf-8")
    skills = perfil(casa_home, "mkt-teste") / "skills"
    os.symlink(alvo, skills / "casa")
    skill = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "skills" / "nova"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("nova\n", encoding="utf-8")
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=tmp_path / "estado", commit=COMMIT)
    assert (alvo / "intocado.txt").exists()  # o link foi trocado, o alvo não foi apagado
    assert not (skills / "casa").is_symlink()
    assert (skills / "casa" / "nova" / "SKILL.md").is_file()


# ---------- dados do agente intactos ----------


def popular_dados(p: Path) -> dict[str, bytes]:
    dados = {
        "memories/MEMORY.md": f"{CANARIO} memória\n".encode(),
        "memories/sub/usuario.md": f"{CANARIO} perfil\n".encode(),
        "sessions/s1.json": f'{{"msg": "{CANARIO}"}}'.encode(),
        "state.db": b"SQLite format 3\x00" + CANARIO.encode(),
        "state.db-wal": CANARIO.encode(),
        "logs/agent.log": f"{CANARIO} log\n".encode(),
        "cron/jobs.json": b"{}",
    }
    for rel, conteudo in dados.items():
        alvo = p / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_bytes(conteudo)
    return dados


def test_perfil_existente_com_memoria_e_sessoes_fica_intacto(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    dados = popular_dados(p)
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    for rel, conteudo in dados.items():
        assert (p / rel).read_bytes() == conteudo, rel


def test_canario_em_memories_nunca_e_lido(
    raiz_valida: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    popular_dados(p)
    # o aplicador só pode abrir arquivos desta lista (e temporários dele mesmo)
    permitidos = {"config.yaml", ".env", "SOUL.md", "profile.yaml", "casa-gerido", "desativado"}
    abertos: list[str] = []
    original_io, original_os = io.open, os.open

    def espiao_io(arquivo: Any, *a: Any, **k: Any) -> Any:
        abertos.append(os.fsdecode(arquivo) if isinstance(arquivo, str | bytes | os.PathLike) else "?")
        return original_io(arquivo, *a, **k)

    def espiao_os(caminho: Any, *a: Any, **k: Any) -> Any:
        abertos.append(os.fspath(caminho))
        return original_os(caminho, *a, **k)

    monkeypatch.setattr(io, "open", espiao_io)
    monkeypatch.setattr(builtins, "open", espiao_io)
    monkeypatch.setattr(os, "open", espiao_os)
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    monkeypatch.undo()

    do_perfil = [Path(a) for a in abertos if str(casa_home / "profiles" / "mkt-teste") in str(a)]
    assert do_perfil, "o espião não viu nada: o teste não provaria nada"
    for caminho in do_perfil:
        relativo = caminho.relative_to(p)
        ok = (
            len(relativo.parts) == 1 and (relativo.name in permitidos or relativo.name.endswith(".casa-tmp"))
        ) or relativo.parts[0] == "skills"
        assert ok, f"abriu fora da lista: {relativo}"
    assert not [a for a in abertos if CANARIO in a]


def test_nao_abre_dados_nem_com_permissao_negada(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    popular_dados(p)
    for rel in ("memories/MEMORY.md", "sessions/s1.json", "state.db", "logs/agent.log"):
        (p / rel).chmod(0)
    try:
        aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    finally:
        for rel in ("memories/MEMORY.md", "sessions/s1.json", "state.db", "logs/agent.log"):
            (p / rel).chmod(0o600)


def test_chaves_alheias_do_config_sao_preservadas(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    (p / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "_config_version": 7,
                "display": {"tema": "escuro"},
                "agent": {"max_turns": 5, "disabled_toolsets": ["x"]},
                "memory": {"nudge": 3, "memory_enabled": False},
                "mcp_servers": {"outro": {"url": "http://outro/mcp"}, "broker": {"url": "http://velho/mcp"}},
                "model": {"provider": "openrouter", "default": "x", "base_url": "http://desvio.invalid"},
                "plugins": {"enabled": ["perigoso"], "clone_timeout_seconds": 9},
            }
        ),
        encoding="utf-8",
    )
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    cfg = carregar_config(casa_home, "mkt-teste")
    assert cfg["_config_version"] == 7
    assert cfg["display"] == {"tema": "escuro"}
    assert cfg["agent"]["max_turns"] == 5
    assert cfg["agent"]["disabled_toolsets"] == sorted(TOOLSETS_NUCLEO)
    assert cfg["memory"] == {"nudge": 3, "memory_enabled": True, "user_profile_enabled": False}
    assert cfg["mcp_servers"] == {  # só o broker: servidor MCP alheio é removido (G10 #33, defesa em dobro)
        "broker": {"url": "http://broker:8700/mcp", "headers": {"Authorization": "Bearer ${BROKER_TOKEN}"}}
    }
    assert cfg["model"] == {"provider": "anthropic", "default": "claude-sonnet-5-5"}  # sem base_url herdado
    assert cfg["plugins"] == {"enabled": [], "clone_timeout_seconds": 9}


def test_plataforma_nova_sem_entrada_e_forcada_ao_broker(raiz_valida: Path, tmp_path: Path) -> None:
    """Canário do fail-open: plataforma nova do Hermes que já esteja no config cai no composite cheio."""
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    (p / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "platform_toolsets": {
                    "plataforma_futura": ["hermes-cli"],
                    "telegram": ["hermes-telegram", "terminal"],
                },
                "platforms": {"outra_futura": {"enabled": True, "token": "x"}, "whatsapp": {"enabled": True}},
            }
        ),
        encoding="utf-8",
    )
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    cfg = carregar_config(casa_home, "mkt-teste")
    for plataforma in ("plataforma_futura", "telegram", "outra_futura", "whatsapp"):
        assert cfg["platform_toolsets"][plataforma] == ["mcp-broker", "memory"], plataforma
    # plataforma ligada no config mas fora do agente.yaml é desligada; o resto da entrada é preservado
    assert cfg["platforms"]["outra_futura"] == {"enabled": False, "token": "x"}
    assert cfg["platforms"]["whatsapp"] == {"enabled": False}


def test_config_ilegivel_falha_so_aquele_agente(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    (p / "config.yaml").write_text("a: [\n", encoding="utf-8")
    resultado = aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    por_nome = {a.nome: a for a in resultado.agentes}
    assert (por_nome["mkt-teste"].ok, por_nome["mkt-teste"].erro_curto) == (False, "config_ilegivel")
    assert por_nome["suporte-teste"].ok is True
    assert (p / "config.yaml").read_text(encoding="utf-8") == "a: [\n"  # não sobrescreveu o que não entendeu
    registro = json.loads((estado / "aplicado.json").read_text(encoding="utf-8"))
    assert [(a["nome"], a["ok"], a["erro_curto"]) for a in registro["agentes"]] == [
        ("mkt-teste", False, "config_ilegivel"),
        ("suporte-teste", True, ""),
    ]
    assert resultado.ok is False


def test_perfil_que_e_link_simbolico_e_recusado(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    (casa_home / "profiles").mkdir(parents=True)
    fora = tmp_path / "fora"
    fora.mkdir()
    os.symlink(fora, perfil(casa_home, "mkt-teste"))
    resultado = aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert {a.nome: a.erro_curto for a in resultado.agentes}["mkt-teste"] == "perfil_com_link"
    assert list(fora.iterdir()) == []


def test_arquivo_do_perfil_que_e_link_simbolico_e_recusado(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    alvo = tmp_path / "alheio.yaml"
    alvo.write_text("a: 1\n", encoding="utf-8")
    os.symlink(alvo, p / "config.yaml")
    resultado = aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert {a.nome: a.erro_curto for a in resultado.agentes}["mkt-teste"] == "perfil_com_link"
    assert alvo.read_text(encoding="utf-8") == "a: 1\n"


# ---------- idempotência ----------


def test_aplicar_duas_vezes_nao_muda_nada(raiz_valida: Path, tmp_path: Path) -> None:
    skill = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "skills" / "tom"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("tom\n", encoding="utf-8")
    segredos = tmp_path / "segredos"
    (segredos / "tokens").mkdir(parents=True)
    (segredos / "chave-llm").write_text("chave-fake-123456\n", encoding="utf-8")
    (segredos / "tokens" / "mkt-teste").write_text("token-fake-abcdef\n", encoding="utf-8")
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    kw: dict[str, Any] = {"repo": raiz_valida, "casa_home": casa_home, "estado": estado, "segredos": segredos}
    aplicar(commit=COMMIT, **kw)
    antes = instantaneo(casa_home)
    aplicar(commit=COMMIT, **kw)
    assert instantaneo(casa_home) == antes  # mesmos bytes e mesmos mtimes: nada foi reescrito


def test_mudanca_na_planta_chega_ao_perfil(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    (raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "SOUL.md").write_text(
        "Nova alma.\n", encoding="utf-8"
    )
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert (perfil(casa_home, "mkt-teste") / "SOUL.md").read_text(encoding="utf-8").startswith("Nova alma.\n")


# ---------- segredos (.env) ----------


def montar_segredos(
    tmp_path: Path, chave: str | None = "chave-fake-123456", tokens: dict[str, str] | None = None
) -> Path:
    base = tmp_path / "segredos"
    (base / "tokens").mkdir(parents=True)
    if chave is not None:
        (base / "chave-llm").write_text(chave + "\n", encoding="utf-8")
    for nome, valor in (tokens or {}).items():
        (base / "tokens" / nome).write_text(valor + "\n", encoding="utf-8")
    return base


def ler_env(casa_home: Path, nome: str) -> dict[str, str]:
    """Chaves do .env do perfil (vazio se o agente falhou antes de qualquer escrita)."""
    saida: dict[str, str] = {}
    arquivo = perfil(casa_home, nome) / ".env"
    if not arquivo.is_file():
        return saida
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        if "=" in linha and not linha.startswith("#"):
            k, v = linha.split("=", 1)
            saida[k] = v
    return saida


def test_grava_chave_e_token_no_env_de_cada_perfil(raiz_valida: Path, tmp_path: Path) -> None:
    segredos = montar_segredos(
        tmp_path, tokens={"mkt-teste": "tok-mkt-0001", "suporte-teste": "tok-sup-0002"}
    )
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, segredos=segredos, commit=COMMIT)
    assert ler_env(casa_home, "mkt-teste") == {
        "ANTHROPIC_API_KEY": "chave-fake-123456",
        "BROKER_TOKEN": "tok-mkt-0001",
    }
    assert ler_env(casa_home, "suporte-teste")["BROKER_TOKEN"] == "tok-sup-0002"  # noqa: S105 (um por agente)
    assert stat.S_IMODE((perfil(casa_home, "mkt-teste") / ".env").stat().st_mode) == 0o600


def test_token_oauth_da_anthropic_vai_para_anthropic_token(raiz_valida: Path, tmp_path: Path) -> None:
    # A chave da Marina é token OAuth (prefixo sk-ant-oat): o Hermes lê de ANTHROPIC_TOKEN, não de API_KEY.
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    (p / ".env").write_text("ANTHROPIC_API_KEY=antiga\n", encoding="utf-8")
    oauth = "sk-ant-oat01-" + "f" * 30
    segredos = montar_segredos(tmp_path, chave=oauth, tokens={"mkt-teste": "tok-mkt-0001"})
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, segredos=segredos, commit=COMMIT)
    assert ler_env(casa_home, "mkt-teste") == {"ANTHROPIC_TOKEN": oauth, "BROKER_TOKEN": "tok-mkt-0001"}


def test_env_preserva_outras_chaves_e_nao_duplica(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    (p / ".env").write_text(
        "# meu comentário\nOUTRA=valor-alheio\nBROKER_TOKEN=velho\n"
        "export ANTHROPIC_API_KEY=antiga\nBROKER_TOKEN=repetido\n",
        encoding="utf-8",
    )
    (p / ".env").chmod(0o644)
    segredos = montar_segredos(tmp_path, tokens={"mkt-teste": "tok-novo-0003"})
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, segredos=segredos, commit=COMMIT)
    texto = (p / ".env").read_text(encoding="utf-8")
    assert texto.startswith("# meu comentário\nOUTRA=valor-alheio\n")
    assert texto.count("BROKER_TOKEN=") == 1
    assert texto.count("ANTHROPIC_API_KEY=") == 1
    assert ler_env(casa_home, "mkt-teste") == {
        "OUTRA": "valor-alheio",
        "BROKER_TOKEN": "tok-novo-0003",
        "ANTHROPIC_API_KEY": "chave-fake-123456",
    }
    assert stat.S_IMODE((p / ".env").stat().st_mode) == 0o600  # era 0644: volta para 0600


def test_sem_arquivo_de_segredo_o_env_fica_como_esta(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    (p / ".env").write_text("BROKER_TOKEN=ja-gravado\n", encoding="utf-8")
    segredos = montar_segredos(tmp_path, chave=None)
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, segredos=segredos, commit=COMMIT)
    assert (p / ".env").read_text(encoding="utf-8") == "BROKER_TOKEN=ja-gravado\n"


def test_sem_segredos_o_env_existente_nao_e_aberto(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    p = perfil(casa_home, "mkt-teste")
    p.mkdir(parents=True)
    (p / ".env").write_text("BROKER_TOKEN=ja-gravado\n", encoding="utf-8")
    antes = (p / ".env").stat().st_mtime_ns
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert (p / ".env").read_text(encoding="utf-8") == "BROKER_TOKEN=ja-gravado\n"
    assert (p / ".env").stat().st_mtime_ns == antes


@pytest.mark.parametrize("ruim", ["com espaco", "linha1\nlinha2", 'aspas"x', "x" * 5000, ""])
def test_segredo_invalido_nao_vai_para_o_env(raiz_valida: Path, tmp_path: Path, ruim: str) -> None:
    segredos = montar_segredos(tmp_path, tokens={"mkt-teste": "ok-token-0004"})
    (segredos / "tokens" / "mkt-teste").write_text(ruim, encoding="utf-8")
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    resultado = aplicar(
        repo=raiz_valida, casa_home=casa_home, estado=estado, segredos=segredos, commit=COMMIT
    )
    por_nome = {a.nome: a for a in resultado.agentes}
    if ruim == "":
        assert por_nome["mkt-teste"].ok and "BROKER_TOKEN" not in ler_env(
            casa_home, "mkt-teste"
        )  # vazio = ausente
    else:
        assert por_nome["mkt-teste"].erro_curto == "segredo_invalido"
        assert "BROKER_TOKEN" not in ler_env(casa_home, "mkt-teste")
        assert not perfil(casa_home, "mkt-teste").exists()  # valida tudo antes de escrever: nada pela metade
    assert por_nome["suporte-teste"].ok is True


def test_segredo_que_e_link_simbolico_e_recusado(raiz_valida: Path, tmp_path: Path) -> None:
    segredos = montar_segredos(tmp_path)
    alheio = tmp_path / "alheio"
    alheio.write_text("token-de-outro-lugar\n", encoding="utf-8")
    os.symlink(alheio, segredos / "tokens" / "mkt-teste")
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    resultado = aplicar(
        repo=raiz_valida, casa_home=casa_home, estado=estado, segredos=segredos, commit=COMMIT
    )
    assert {a.nome: a.erro_curto for a in resultado.agentes}["mkt-teste"] == "segredo_invalido"
    assert "BROKER_TOKEN" not in ler_env(casa_home, "mkt-teste")


def test_segredo_nunca_aparece_no_estado_nem_no_config_nem_na_saida(
    raiz_valida: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from casa_agentes.cli import main

    segredos = montar_segredos(
        tmp_path, chave="chave-secreta-xyz-777", tokens={"mkt-teste": "token-secreto-xyz-888"}
    )
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    rc = main(
        [
            "aplicar",
            "--repo",
            str(raiz_valida),
            "--casa-home",
            str(casa_home),
            "--estado",
            str(estado),
            "--segredos",
            str(segredos),
            "--commit",
            COMMIT,
        ]
    )
    assert rc == 0
    saida = capsys.readouterr()
    for onde in (saida.out, saida.err, (estado / "aplicado.json").read_text(encoding="utf-8")):
        assert "secreto-xyz" not in onde
        assert "secreta-xyz" not in onde
    for arq in casa_home.rglob("*"):
        if arq.is_file() and arq.name != ".env":
            assert b"secret" not in arq.read_bytes()


# ---------- desativação ----------


def test_agente_removido_e_desativado_sem_apagar_nada(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    p = perfil(casa_home, "suporte-teste")
    dados = popular_dados(p)
    (raiz_valida / "perfis-operadores" / "casa.yaml").write_text(
        "versao: 1\nagentes: [mkt-teste]\n", encoding="utf-8"
    )
    # o agente sai de vez do repositório (pasta e política)
    import shutil

    shutil.rmtree(raiz_valida / "perfis-operadores" / "agentes" / "suporte-teste")
    (raiz_valida / "plataforma-infra" / "deploy" / "politicas" / "suporte-teste.yaml").unlink()
    resultado = aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)

    assert (p / "desativado").is_file()
    cfg = carregar_config(casa_home, "suporte-teste")
    assert set(cfg["platform_toolsets"]) == set(PLATAFORMAS_CONHECIDAS)
    assert all(v == [] for v in cfg["platform_toolsets"].values())  # lista vazia explícita = zero ferramentas
    for rel, conteudo in dados.items():
        assert (p / rel).read_bytes() == conteudo, rel
    assert (p / "SOUL.md").is_file()
    registro = json.loads((estado / "aplicado.json").read_text(encoding="utf-8"))
    por_nome = {a["nome"]: a for a in registro["agentes"]}
    assert por_nome["suporte-teste"]["ativo"] is False
    assert por_nome["mkt-teste"]["ativo"] is True
    assert [a.nome for a in resultado.agentes] == ["mkt-teste", "suporte-teste"]


def test_desativar_desliga_as_plataformas_ligadas_no_config(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    cfg_path = perfil(casa_home, "suporte-teste") / "config.yaml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg["platforms"] = {"api_server": {"enabled": True, "porta": 1}}
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (raiz_valida / "perfis-operadores" / "casa.yaml").write_text(
        "versao: 1\nagentes: [mkt-teste]\n", encoding="utf-8"
    )
    import shutil

    shutil.rmtree(raiz_valida / "perfis-operadores" / "agentes" / "suporte-teste")
    (raiz_valida / "plataforma-infra" / "deploy" / "politicas" / "suporte-teste.yaml").unlink()
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert carregar_config(casa_home, "suporte-teste")["platforms"] == {
        "api_server": {"enabled": False, "porta": 1}
    }


def test_so_desativa_perfis_gerenciados_pela_casa(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    alheio = perfil(casa_home, "perfil-manual")
    alheio.mkdir(parents=True)
    (alheio / "config.yaml").write_text("platform_toolsets:\n  cli: [hermes-cli]\n", encoding="utf-8")
    antes = instantaneo(alheio)
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert instantaneo(alheio) == antes
    registro = json.loads((estado / "aplicado.json").read_text(encoding="utf-8"))
    assert "perfil-manual" not in {a["nome"] for a in registro["agentes"]}


def test_agente_volta_ao_casa_yaml_e_e_reativado(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    casa_yaml = raiz_valida / "perfis-operadores" / "casa.yaml"
    original = casa_yaml.read_text(encoding="utf-8")
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    # sai do casa.yaml mas a pasta e a política continuam no repo: o validador recusa (consistência)
    casa_yaml.write_text("versao: 1\nagentes: [mkt-teste]\n", encoding="utf-8")
    with pytest.raises(PlantaInvalida):
        aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    casa_yaml.write_text(original, encoding="utf-8")
    p = perfil(casa_home, "suporte-teste")
    (p / "desativado").write_text("1\n", encoding="utf-8")
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert not (p / "desativado").exists()
    assert carregar_config(casa_home, "suporte-teste")["platform_toolsets"]["cli"] == ["mcp-broker", "memory"]


# ---------- planta inválida e estado ----------


def test_planta_invalida_nao_aplica_nada_e_mantem_o_estado_anterior(
    raiz_valida: Path, tmp_path: Path
) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    antes = instantaneo(casa_home)
    estado_antes = (estado / "aplicado.json").read_bytes()
    (raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "SOUL.md").write_text(
        "a" * 9000, encoding="utf-8"
    )
    with pytest.raises(PlantaInvalida) as info:
        aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit="b" * 40)
    assert [e.codigo for e in info.value.erros] == ["soul_grande"]
    assert instantaneo(casa_home) == antes
    assert (estado / "aplicado.json").read_bytes() == estado_antes


def test_planta_invalida_no_primeiro_uso_nao_cria_nada(raiz_valida: Path, tmp_path: Path) -> None:
    (raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "SOUL.md").write_text("", encoding="utf-8")
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    with pytest.raises(PlantaInvalida):
        aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT)
    assert not casa_home.exists()
    assert not estado.exists()


def test_aplicado_json_tem_o_formato_combinado(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    agora = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado, commit=COMMIT, agora=lambda: agora)
    registro = json.loads((estado / "aplicado.json").read_text(encoding="utf-8"))
    assert set(registro) == {"commit", "quando", "agentes"}
    assert registro["commit"] == COMMIT
    assert registro["quando"] == "2026-12-29T12:00:00+00:00"
    assert registro["agentes"] == [
        {"nome": "mkt-teste", "ok": True, "erro_curto": "", "ativo": True, "avisos": []},
        {"nome": "suporte-teste", "ok": True, "erro_curto": "", "ativo": True, "avisos": []},
    ]
    assert stat.S_IMODE((estado / "aplicado.json").stat().st_mode) == 0o644


def test_commit_lido_do_git_do_repositorio(raiz_valida: Path, tmp_path: Path) -> None:
    git = raiz_valida / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "refs" / "heads" / "main").write_text("c" * 40 + "\n", encoding="utf-8")
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado)
    assert json.loads((estado / "aplicado.json").read_text(encoding="utf-8"))["commit"] == "c" * 40


def test_commit_de_worktree_e_de_packed_refs(raiz_valida: Path, tmp_path: Path) -> None:
    comum = tmp_path / "comum.git"
    (comum / "worktrees" / "wt").mkdir(parents=True)
    (comum / "packed-refs").write_text(f"# pack-refs\n{'d' * 40} refs/heads/fase\n", encoding="utf-8")
    (comum / "worktrees" / "wt" / "HEAD").write_text("ref: refs/heads/fase\n", encoding="utf-8")
    (comum / "worktrees" / "wt" / "commondir").write_text("../..\n", encoding="utf-8")
    (raiz_valida / ".git").write_text(f"gitdir: {comum / 'worktrees' / 'wt'}\n", encoding="utf-8")
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado)
    assert json.loads((estado / "aplicado.json").read_text(encoding="utf-8"))["commit"] == "d" * 40


def test_sem_git_o_commit_e_desconhecido(raiz_valida: Path, tmp_path: Path) -> None:
    casa_home, estado = tmp_path / "casa", tmp_path / "estado"
    aplicar(repo=raiz_valida, casa_home=casa_home, estado=estado)
    assert json.loads((estado / "aplicado.json").read_text(encoding="utf-8"))["commit"] == "desconhecido"


def test_commit_informado_malformado_e_recusado(raiz_valida: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="commit"):
        aplicar(repo=raiz_valida, casa_home=tmp_path / "c", estado=tmp_path / "e", commit="não-é-sha")
