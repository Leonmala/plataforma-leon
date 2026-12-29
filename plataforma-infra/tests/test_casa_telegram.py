"""Canal Telegram (v2.10): só liga com token do bot E um único dono; nunca grava grupos/canal-base."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from casa_agentes.aplicar import ResultadoAplicacao, aplicar
from casa_agentes.cli import main
from casa_agentes.constantes import PLATAFORMAS_CONHECIDAS
from casa_agentes.validar import validar

COMMIT = "b" * 40
# Valores fictícios, com o formato do Telegram (número:segredo) e um único ID numérico.
BOT = "123456789:fakefakefakefakefakefakefake"
BOT_SUPORTE = "987654321:outrofakeoutrofakeoutrofake"
DONO = "424242"
AVISO_DONO = "telegram_sem_dono"
AVISO_TOKEN = "telegram_sem_token"  # noqa: S105 (nome de aviso, não é senha)


def pedir_telegram(raiz: Path, agente: str = "mkt-teste") -> None:
    arq = raiz / "perfis-operadores" / "agentes" / agente / "agente.yaml"
    arq.write_text(
        arq.read_text(encoding="utf-8").replace("plataformas: []", "plataformas: [telegram]"),
        encoding="utf-8",
    )


def montar(tmp_path: Path, bot: str | None = BOT, dono: str | None = DONO, agente: str = "mkt-teste") -> Path:
    base = tmp_path / "segredos"
    (base / "tokens").mkdir(parents=True, exist_ok=True)
    (base / "chave-llm").write_text("chave-fake-123456\n", encoding="utf-8")
    (base / "tokens" / agente).write_text("tok-broker-0001\n", encoding="utf-8")
    if bot is not None:
        (base / agente).mkdir(exist_ok=True)
        (base / agente / "telegram-token").write_text(bot + "\n", encoding="utf-8")
    if dono is not None:
        (base / "leon-telegram-id").write_text(dono + "\n", encoding="utf-8")
    return base


def rodar(raiz: Path, tmp_path: Path, segredos: Path | None) -> ResultadoAplicacao:
    return aplicar(
        repo=raiz, casa_home=tmp_path / "casa", estado=tmp_path / "estado", segredos=segredos, commit=COMMIT
    )


def perfil(tmp_path: Path, nome: str = "mkt-teste") -> Path:
    return tmp_path / "casa" / "profiles" / nome


def env_do(tmp_path: Path, nome: str = "mkt-teste") -> dict[str, str]:
    saida: dict[str, str] = {}
    arq = perfil(tmp_path, nome) / ".env"
    for linha in arq.read_text(encoding="utf-8").splitlines() if arq.is_file() else []:
        if "=" in linha and not linha.startswith("#"):
            k, v = linha.split("=", 1)
            saida[k] = v
    return saida


def config_do(tmp_path: Path, nome: str = "mkt-teste") -> dict[str, Any]:
    carregado = yaml.safe_load((perfil(tmp_path, nome) / "config.yaml").read_text(encoding="utf-8"))
    assert isinstance(carregado, dict)
    return {str(k): v for k, v in carregado.items()}


def avisos_de(resultado: ResultadoAplicacao, nome: str = "mkt-teste") -> tuple[str, ...]:
    return {a.nome: a for a in resultado.agentes}[nome].avisos


# ---------- validador ----------


def test_telegram_e_plataforma_conhecida_e_o_validador_a_aceita(raiz_valida: Path) -> None:
    assert "telegram" in PLATAFORMAS_CONHECIDAS
    pedir_telegram(raiz_valida)
    assert validar(raiz_valida) == []


def test_validador_continua_recusando_plataforma_fora_da_lista(raiz_valida: Path) -> None:
    arq = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "agente.yaml"
    arq.write_text(
        arq.read_text(encoding="utf-8").replace("plataformas: []", "plataformas: [telegran]"),
        encoding="utf-8",
    )
    assert [e.codigo for e in validar(raiz_valida)] == ["plataforma_desconhecida"]


@pytest.mark.parametrize("nome", ["tokens", "chave-llm", "leon-telegram-id"])
def test_nome_de_agente_nao_colide_com_o_layout_dos_segredos(raiz_valida: Path, nome: str) -> None:
    (raiz_valida / "perfis-operadores" / "casa.yaml").write_text(
        f"versao: 1\nagentes: [{nome}]\n", encoding="utf-8"
    )
    assert "nome_invalido" in [e.codigo for e in validar(raiz_valida)]


# ---------- liga só com token E dono ----------


def test_com_token_e_dono_liga_e_grava_as_duas_variaveis(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path))
    assert avisos_de(resultado) == ()
    env = env_do(tmp_path)
    assert env["TELEGRAM_BOT_TOKEN"] == BOT
    assert env["TELEGRAM_ALLOWED_USERS"] == DONO
    assert (perfil(tmp_path) / ".env").stat().st_mode & 0o777 == 0o600
    cfg = config_do(tmp_path)
    assert cfg["platforms"] == {"telegram": {"enabled": True}}
    assert cfg["platform_toolsets"]["telegram"] == ["mcp-broker", "memory"]


def test_so_o_dono_nenhuma_lista_nem_curinga(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    rodar(raiz_valida, tmp_path, montar(tmp_path))
    assert "," not in env_do(tmp_path)["TELEGRAM_ALLOWED_USERS"]
    assert not any(k.startswith("TELEGRAM_GROUP_") for k in env_do(tmp_path))
    assert "TELEGRAM_HOME_CHANNEL" not in env_do(tmp_path)
    assert "GATEWAY_ALLOW_ALL_USERS" not in env_do(tmp_path)


def test_sem_dono_nao_liga_e_marca_telegram_sem_dono(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path, dono=None))
    assert avisos_de(resultado) == (AVISO_DONO,)
    env = env_do(tmp_path)
    assert "TELEGRAM_BOT_TOKEN" not in env  # sem as duas variáveis o gateway não sobe o bot
    assert "TELEGRAM_ALLOWED_USERS" not in env
    assert env["BROKER_TOKEN"] == "tok-broker-0001"  # noqa: S105 (o resto do agente é aplicado normalmente)
    cfg = config_do(tmp_path)
    assert cfg["platforms"] == {"telegram": {"enabled": False}}
    assert cfg["platform_toolsets"]["telegram"] == ["mcp-broker", "memory"]
    registro = json.loads((tmp_path / "estado" / "aplicado.json").read_text(encoding="utf-8"))
    mkt = next(a for a in registro["agentes"] if a["nome"] == "mkt-teste")
    assert mkt["avisos"] == [AVISO_DONO]
    assert mkt["ok"] is True


def test_sem_token_do_bot_nao_liga_e_marca_telegram_sem_token(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path, bot=None))
    assert avisos_de(resultado) == (AVISO_TOKEN,)
    assert "TELEGRAM_ALLOWED_USERS" not in env_do(tmp_path)  # o dono sozinho também não fica no .env
    assert config_do(tmp_path)["platforms"] == {"telegram": {"enabled": False}}


def test_sem_nenhum_dos_dois_marca_os_dois_avisos(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path, bot=None, dono=None))
    assert avisos_de(resultado) == (AVISO_TOKEN, AVISO_DONO)


def test_sem_diretorio_de_segredos_nao_liga(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, None)
    assert avisos_de(resultado) == (AVISO_TOKEN, AVISO_DONO)
    assert config_do(tmp_path)["platforms"] == {"telegram": {"enabled": False}}


def test_agente_sem_telegram_no_agente_yaml_nao_recebe_nem_avisa(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)  # só o mkt-teste pede
    segredos = montar(tmp_path)
    (segredos / "suporte-teste").mkdir()
    (segredos / "suporte-teste" / "telegram-token").write_text(BOT_SUPORTE + "\n", encoding="utf-8")
    resultado = rodar(raiz_valida, tmp_path, segredos)
    assert avisos_de(resultado, "suporte-teste") == ()
    env = env_do(tmp_path, "suporte-teste")
    assert "TELEGRAM_BOT_TOKEN" not in env
    assert "TELEGRAM_ALLOWED_USERS" not in env
    assert "platforms" not in config_do(tmp_path, "suporte-teste")


def test_cada_agente_recebe_o_proprio_bot(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida, "mkt-teste")
    pedir_telegram(raiz_valida, "suporte-teste")
    segredos = montar(tmp_path)
    (segredos / "suporte-teste").mkdir()
    (segredos / "suporte-teste" / "telegram-token").write_text(BOT_SUPORTE + "\n", encoding="utf-8")
    rodar(raiz_valida, tmp_path, segredos)
    assert env_do(tmp_path, "mkt-teste")["TELEGRAM_BOT_TOKEN"] == BOT
    assert env_do(tmp_path, "suporte-teste")["TELEGRAM_BOT_TOKEN"] == BOT_SUPORTE
    assert env_do(tmp_path, "suporte-teste")["TELEGRAM_ALLOWED_USERS"] == DONO


# ---------- formato inválido: recusa sem escrever nada ----------


@pytest.mark.parametrize("dono", ["1,2", "*", "abc", "12 34", "-100123", "1" * 25])
def test_dono_fora_do_formato_e_recusado(raiz_valida: Path, tmp_path: Path, dono: str) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path, dono=dono))
    mkt = {a.nome: a for a in resultado.agentes}["mkt-teste"]
    assert mkt.ok is False
    assert mkt.erro_curto == "segredo_invalido"
    assert not perfil(tmp_path).exists()


@pytest.mark.parametrize(
    "bot", ["sem-dois-pontos", "12:curto", "123456789:com espaco no meio do token", "x" * 9000]
)
def test_token_do_bot_fora_do_formato_e_recusado(raiz_valida: Path, tmp_path: Path, bot: str) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path, bot=bot))
    assert {a.nome: a.erro_curto for a in resultado.agentes}["mkt-teste"] == "segredo_invalido"
    assert not perfil(tmp_path).exists()


def test_token_do_bot_que_e_link_simbolico_e_recusado(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    segredos = montar(tmp_path, bot=None)
    alheio = tmp_path / "alheio"
    alheio.write_text(BOT + "\n", encoding="utf-8")
    (segredos / "mkt-teste").mkdir()
    os.symlink(alheio, segredos / "mkt-teste" / "telegram-token")
    resultado = rodar(raiz_valida, tmp_path, segredos)
    assert {a.nome: a.erro_curto for a in resultado.agentes}["mkt-teste"] == "segredo_invalido"


def test_arquivo_vazio_conta_como_ausente(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path, dono=""))
    assert avisos_de(resultado) == (AVISO_DONO,)


# ---------- o que o .env já tinha ----------


def escrever_env(tmp_path: Path, texto: str) -> None:
    perfil(tmp_path).mkdir(parents=True)
    (perfil(tmp_path) / ".env").write_text(texto, encoding="utf-8")


def test_variaveis_proibidas_do_env_sao_removidas_e_o_resto_fica(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    escrever_env(
        tmp_path,
        "# meu comentario\nOUTRA=valor-alheio\nTELEGRAM_GROUP_ALLOWED_USERS=1,2\n"
        "TELEGRAM_GROUP_ALLOWED_CHATS=-100\n"
        "TELEGRAM_HOME_CHANNEL=777\nGATEWAY_ALLOW_ALL_USERS=true\n",
    )
    rodar(raiz_valida, tmp_path, montar(tmp_path))
    env = env_do(tmp_path)
    assert env["OUTRA"] == "valor-alheio"
    assert env["TELEGRAM_ALLOWED_USERS"] == DONO
    for proibida in (
        "TELEGRAM_GROUP_ALLOWED_USERS",
        "TELEGRAM_GROUP_ALLOWED_CHATS",
        "TELEGRAM_HOME_CHANNEL",
        "GATEWAY_ALLOW_ALL_USERS",
    ):
        assert proibida not in env
    assert "# meu comentario" in (perfil(tmp_path) / ".env").read_text(encoding="utf-8")


def test_proibidas_saem_mesmo_sem_telegram_e_sem_segredos(raiz_valida: Path, tmp_path: Path) -> None:
    escrever_env(tmp_path, "TELEGRAM_HOME_CHANNEL=777\nTELEGRAM_GROUP_ALLOWED_USERS=9\nOUTRA=ficou\n")
    rodar(raiz_valida, tmp_path, None)
    assert env_do(tmp_path) == {"OUTRA": "ficou"}


def test_dono_antigo_com_lista_no_env_e_trocado_pelo_dos_segredos(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    escrever_env(tmp_path, f"TELEGRAM_BOT_TOKEN={BOT}\nTELEGRAM_ALLOWED_USERS=1,2,3\n")
    rodar(raiz_valida, tmp_path, montar(tmp_path))
    assert env_do(tmp_path)["TELEGRAM_ALLOWED_USERS"] == DONO


def test_lista_no_env_sem_dono_nos_segredos_nao_liga_e_remove(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    escrever_env(tmp_path, f"TELEGRAM_BOT_TOKEN={BOT}\nTELEGRAM_ALLOWED_USERS=1,2,3\n")
    resultado = rodar(raiz_valida, tmp_path, montar(tmp_path, dono=None))
    assert avisos_de(resultado) == (AVISO_DONO,)
    assert "TELEGRAM_ALLOWED_USERS" not in env_do(tmp_path)
    assert "TELEGRAM_BOT_TOKEN" not in env_do(tmp_path)


def test_sem_segredos_novos_vale_o_que_ja_esta_certo_no_env(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    escrever_env(tmp_path, f"TELEGRAM_BOT_TOKEN={BOT}\nTELEGRAM_ALLOWED_USERS={DONO}\n")
    resultado = rodar(raiz_valida, tmp_path, None)
    assert avisos_de(resultado) == ()
    assert config_do(tmp_path)["platforms"] == {"telegram": {"enabled": True}}
    assert env_do(tmp_path)["TELEGRAM_BOT_TOKEN"] == BOT


def test_agente_que_deixou_de_pedir_telegram_perde_as_variaveis(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    rodar(raiz_valida, tmp_path, montar(tmp_path))
    assert "TELEGRAM_BOT_TOKEN" in env_do(tmp_path)
    arq = raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste" / "agente.yaml"
    arq.write_text(
        arq.read_text(encoding="utf-8").replace("plataformas: [telegram]", "plataformas: []"),
        encoding="utf-8",
    )
    rodar(raiz_valida, tmp_path, tmp_path / "segredos")  # os mesmos arquivos da primeira rodada
    env = env_do(tmp_path)
    assert "TELEGRAM_BOT_TOKEN" not in env
    assert "TELEGRAM_ALLOWED_USERS" not in env
    assert config_do(tmp_path)["platforms"] == {"telegram": {"enabled": False}}


def test_agente_desativado_perde_o_bot(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    rodar(raiz_valida, tmp_path, montar(tmp_path))
    (raiz_valida / "perfis-operadores" / "casa.yaml").write_text(
        "versao: 1\nagentes: [suporte-teste]\n", encoding="utf-8"
    )
    shutil.rmtree(raiz_valida / "perfis-operadores" / "agentes" / "mkt-teste")
    (raiz_valida / "plataforma-infra" / "deploy" / "politicas" / "mkt-teste.yaml").unlink()
    rodar(raiz_valida, tmp_path, tmp_path / "segredos")
    env = env_do(tmp_path)
    assert "TELEGRAM_BOT_TOKEN" not in env
    assert "TELEGRAM_ALLOWED_USERS" not in env
    assert (perfil(tmp_path) / "desativado").is_file()
    cfg = config_do(tmp_path)
    assert all(v == [] for v in cfg["platform_toolsets"].values())
    assert cfg["platforms"] == {"telegram": {"enabled": False}}


# ---------- idempotência e sigilo ----------


def test_segunda_aplicacao_nao_mexe_no_env(raiz_valida: Path, tmp_path: Path) -> None:
    pedir_telegram(raiz_valida)
    segredos = montar(tmp_path)
    rodar(raiz_valida, tmp_path, segredos)
    arq = perfil(tmp_path) / ".env"
    antes, mtime = arq.read_bytes(), arq.stat().st_mtime_ns
    rodar(raiz_valida, tmp_path, segredos)
    assert arq.read_bytes() == antes
    assert arq.stat().st_mtime_ns == mtime


def test_token_e_dono_nunca_aparecem_na_saida_nem_no_estado_nem_no_config(
    raiz_valida: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pedir_telegram(raiz_valida)
    segredos = montar(tmp_path, dono=None)
    rc = main(
        [
            "aplicar",
            "--repo", str(raiz_valida),
            "--casa-home", str(tmp_path / "casa"),
            "--estado", str(tmp_path / "estado"),
            "--segredos", str(segredos),
            "--commit", COMMIT,
        ]
    )  # fmt: skip
    assert rc == 0  # aviso não é falha
    saida = capsys.readouterr()
    assert "OK mkt-teste telegram_sem_dono" in saida.out
    for onde in (saida.out, saida.err, (tmp_path / "estado" / "aplicado.json").read_text(encoding="utf-8")):
        assert "fakefake" not in onde
    for arq in (tmp_path / "casa").rglob("*"):
        if arq.is_file() and arq.name != ".env":
            assert b"fakefake" not in arq.read_bytes()
