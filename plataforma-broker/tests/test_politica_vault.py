"""Política: chave `vault` (escrita, limite_mb), ferramentas vault_* e códigos de erro enumerados."""

from __future__ import annotations

from pathlib import Path

import pytest

from plataforma_broker.politica import (
    FERRAMENTAS_VAULT,
    PoliticaInvalida,
    PoliticasVigentes,
    carregar_politica,
)
from tests.fakes import politicas_exemplo

LEITURA = """\
agente: mkt
ferramentas: [vault_listar, vault_ler, vault_buscar]
vault:
  limite_mb: 20
"""
COMPLETA = """\
agente: mkt
ferramentas: [vault_listar, vault_ler, vault_buscar, vault_escrever]
vault:
  escrita: true
  limite_mb: 200
"""


def _gravar(pasta: Path, texto: str, nome: str = "mkt.yaml") -> Path:
    arq = pasta / nome
    arq.write_text(texto, encoding="utf-8")
    return arq


def test_vault_so_leitura_carrega(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, LEITURA))
    assert p.vault_escrita is False and p.vault_limite_mb == 20
    assert set(p.ferramentas) == {"vault_listar", "vault_ler", "vault_buscar"}


def test_vault_com_escrita_carrega(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, COMPLETA))
    assert p.vault_escrita is True and p.vault_limite_mb == 200
    assert set(p.ferramentas) == FERRAMENTAS_VAULT


def test_sem_vault_o_padrao_e_negar(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, "agente: mkt\nferramentas: [wa_search]\n"))
    assert p.vault_escrita is False and p.vault_limite_mb == 0


@pytest.mark.parametrize("ferramenta", sorted(FERRAMENTAS_VAULT))
def test_ferramenta_de_vault_sem_a_chave_vault_e_invalida(tmp_path: Path, ferramenta: str) -> None:
    with pytest.raises(PoliticaInvalida, match="vault") as e:
        carregar_politica(_gravar(tmp_path, f"agente: mkt\nferramentas: [{ferramenta}]\n"))
    assert e.value.codigo == "vault_ausente"


def test_vault_escrever_exige_escrita_true(tmp_path: Path) -> None:
    for corpo in ("  limite_mb: 5\n", "  escrita: false\n  limite_mb: 5\n"):
        texto = f"agente: mkt\nferramentas: [vault_escrever]\nvault:\n{corpo}"
        with pytest.raises(PoliticaInvalida, match="vault_escrever") as e:
            carregar_politica(_gravar(tmp_path, texto))
        assert e.value.codigo == "escrita_exigida"


@pytest.mark.parametrize("limite", ["0", "201", "-1", "1.5", '"10"', "true", "null", "[10]"])
def test_limite_mb_fora_de_1_a_200_e_invalido(tmp_path: Path, limite: str) -> None:
    texto = f"agente: mkt\nferramentas: [vault_ler]\nvault:\n  limite_mb: {limite}\n"
    with pytest.raises(PoliticaInvalida, match="limite_mb") as e:
        carregar_politica(_gravar(tmp_path, texto))
    assert e.value.codigo == "vault_limite_invalido"


def test_limite_mb_e_obrigatorio(tmp_path: Path) -> None:
    texto = "agente: mkt\nferramentas: [vault_ler]\nvault:\n  escrita: false\n"
    with pytest.raises(PoliticaInvalida, match="limite_mb") as e:
        carregar_politica(_gravar(tmp_path, texto))
    assert e.value.codigo == "vault_limite_invalido"


def test_limites_extremos_sao_validos(tmp_path: Path) -> None:
    for limite in (1, 200):
        texto = f"agente: mkt\nferramentas: [vault_ler]\nvault:\n  limite_mb: {limite}\n"
        assert carregar_politica(_gravar(tmp_path, texto)).vault_limite_mb == limite


def test_chave_desconhecida_e_escrita_nao_booleana_em_vault(tmp_path: Path) -> None:
    base = "agente: mkt\nferramentas: [vault_ler]\nvault:\n  limite_mb: 5\n"
    with pytest.raises(PoliticaInvalida, match="desconhecida") as e:
        carregar_politica(_gravar(tmp_path, base + "  caminho: /x\n"))
    assert e.value.codigo == "chave_desconhecida"
    with pytest.raises(PoliticaInvalida, match="vault.escrita") as e2:
        carregar_politica(_gravar(tmp_path, base + '  escrita: "sim"\n'))
    assert e2.value.codigo == "booleano_invalido"


def test_vault_que_nao_e_mapa_e_invalido(tmp_path: Path) -> None:
    with pytest.raises(PoliticaInvalida) as e:
        carregar_politica(_gravar(tmp_path, "agente: mkt\nferramentas: [vault_ler]\nvault: 5\n"))
    assert e.value.codigo == "estrutura_invalida"


def test_vault_sem_ferramenta_de_vault_e_valido(tmp_path: Path) -> None:
    texto = "agente: mkt\nferramentas: [wa_search]\nvault:\n  limite_mb: 5\n"
    assert carregar_politica(_gravar(tmp_path, texto)).vault_limite_mb == 5


@pytest.mark.parametrize(
    ("texto", "codigo"),
    [
        ("agente: [", "yaml_invalido"),
        ("- a\n- b\n", "estrutura_invalida"),
        ("agente: mkt\nferramentas: [x]\nfoo: 1\n", "chave_desconhecida"),
        ("agente: MKT\nferramentas: []\n", "agente_invalido"),
        ("agente: outro\nferramentas: []\n", "agente_diverge_do_nome"),
        ("agente: mkt\n", "ferramentas_ausente"),
        ("agente: mkt\nferramentas: [terminal]\n", "ferramenta_desconhecida"),
        ("agente: mkt\nferramentas: wa_search\n", "lista_invalida"),
        ("agente: mkt\nferramentas: [wa_search]\nwhatsapp:\n  conversas: [sem-arroba]\n", "jid_invalido"),
        ("agente: mkt\nferramentas: [wa_enviar]\n", "escrita_exigida"),
        ("agente: mkt\nferramentas: [mail_search]\n", "gmail_dominios_ausente"),
        ("agente: mkt\nferramentas: [wa_search]\ngmail:\n  dominios: ['*.com']\n", "dominios_invalidos"),
    ],
)
def test_codigos_de_erro_enumerados(tmp_path: Path, texto: str, codigo: str) -> None:
    with pytest.raises(PoliticaInvalida) as e:
        carregar_politica(_gravar(tmp_path, texto))
    assert e.value.codigo == codigo


def test_codigo_nao_carrega_texto_do_yaml(tmp_path: Path) -> None:
    texto = "agente: mkt\nferramentas: [CANARIO-SEGREDO-123]\n"
    with pytest.raises(PoliticaInvalida) as e:
        carregar_politica(_gravar(tmp_path, texto))
    assert "CANARIO" not in e.value.codigo and e.value.codigo == "ferramenta_desconhecida"


# --- PoliticasVigentes -----------------------------------------------------------------------------------
def test_vigentes_e_um_mapa_que_troca_de_uma_vez() -> None:
    inicial = politicas_exemplo()
    vig = PoliticasVigentes({"a": inicial["a"]})
    assert list(vig) == ["a"] and len(vig) == 1 and vig["a"] is inicial["a"]
    assert vig.get("b") is None and "b" not in vig
    vig.substituir({"b": inicial["b"], "c": inicial["c"]})
    assert sorted(vig) == ["b", "c"] and vig.get("a") is None
    vig.substituir({})
    assert len(vig) == 0


def test_vigentes_nao_e_afetado_por_mutacao_do_dict_de_origem() -> None:
    origem = {"a": politicas_exemplo()["a"]}
    vig = PoliticasVigentes(origem)
    origem.clear()
    assert "a" in vig
