from __future__ import annotations

from pathlib import Path

import pytest

from plataforma_broker.politica import Politica, PoliticaInvalida, carregar_politica, carregar_politicas

VALIDA = """\
agente: mkt-powerdente
ferramentas: [wa_conversas, wa_search, wa_thread]
whatsapp:
  conversas: ["120363000000000009@g.us"]
  grupos_com_privados: ["120363000000000001@g.us"]
  grupos_com_privados_por_nome: ["Power Communication"]
"""


def _gravar(pasta: Path, nome: str, texto: str) -> Path:
    arq = pasta / nome
    arq.write_text(texto, encoding="utf-8")
    return arq


def test_politica_valida_carrega(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, "mkt-powerdente.yaml", VALIDA))
    assert isinstance(p, Politica)
    assert p.agente == "mkt-powerdente"
    assert set(p.ferramentas) == {"wa_conversas", "wa_search", "wa_thread"}
    assert p.conversas == ("120363000000000009@g.us",)
    assert p.grupos_com_privados == ("120363000000000001@g.us",)
    assert p.grupos_com_privados_por_nome == ("Power Communication",)
    assert len(p.hash) == 64


def test_whatsapp_omitido_nega_tudo(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, "x.yaml", "agente: x\nferramentas: [wa_search]\n"))
    assert p.conversas == () and p.grupos_com_privados == () and p.grupos_com_privados_por_nome == ()


INVALIDAS = {
    "chave_desconhecida_topo": "agente: x\nferramentas: [wa_search]\ncalendario: {}\n",
    "chave_desconhecida_whatsapp": "agente: x\nferramentas: [wa_search]\nwhatsapp:\n  tudo: true\n",
    "ferramenta_desconhecida": "agente: x\nferramentas: [wa_search, mail_send]\n",
    "ferramentas_ausente": "agente: x\n",
    "agente_ausente": "ferramentas: [wa_search]\n",
    "ferramentas_nao_lista": "agente: x\nferramentas: wa_search\n",
    "ferramenta_nao_texto": "agente: x\nferramentas: [1]\n",
    "agente_diferente_do_arquivo": "agente: y\nferramentas: [wa_search]\n",
    "agente_nome_ruim": "agente: 'X Y!'\nferramentas: [wa_search]\n",
    "yaml_quebrado": "agente: [x\n",
    "vazio": "",
    "raiz_nao_mapa": "- a\n- b\n",
    "conversas_nao_lista": "agente: x\nferramentas: [wa_search]\nwhatsapp:\n  conversas: 123@g.us\n",
    "conversa_nao_texto": "agente: x\nferramentas: [wa_search]\nwhatsapp:\n  conversas: [123]\n",
    "conversa_vazia": "agente: x\nferramentas: [wa_search]\nwhatsapp:\n  conversas: ['']\n",
    "jid_sem_arroba": "agente: x\nferramentas: [wa_search]\nwhatsapp:\n  conversas: [abc]\n",
    "jid_curinga": "agente: x\nferramentas: [wa_search]\nwhatsapp:\n  conversas: ['*@g.us']\n",
    "whatsapp_nao_mapa": "agente: x\nferramentas: [wa_search]\nwhatsapp: [a]\n",
    "chave_duplicada": "agente: x\nferramentas: [wa_search]\nferramentas: [wa_thread]\n",
    "tag_python": "agente: x\nferramentas: !!python/object/apply:os.getcwd []\n",
}


@pytest.mark.parametrize("caso", sorted(INVALIDAS))
def test_politica_invalida_levanta(tmp_path: Path, caso: str) -> None:
    with pytest.raises(PoliticaInvalida):
        carregar_politica(_gravar(tmp_path, "x.yaml", INVALIDAS[caso]))


def test_arquivo_binario_invalido(tmp_path: Path) -> None:
    arq = tmp_path / "x.yaml"
    arq.write_bytes(b"\xff\xfe\x00agente")
    with pytest.raises(PoliticaInvalida):
        carregar_politica(arq)


def test_diretorio_com_uma_invalida_nao_sobe(tmp_path: Path) -> None:
    _gravar(tmp_path, "mkt-powerdente.yaml", VALIDA)
    _gravar(tmp_path, "ruim.yaml", "agente: ruim\nferramentas: [xpto]\n")
    with pytest.raises(PoliticaInvalida, match="ruim.yaml"):
        carregar_politicas(tmp_path)


def test_diretorio_valido_e_ignora_outros_arquivos(tmp_path: Path) -> None:
    _gravar(tmp_path, "mkt-powerdente.yaml", VALIDA)
    _gravar(tmp_path, "outro.yaml", "agente: outro\nferramentas: [wa_conversas]\n")
    _gravar(tmp_path, "nota.txt", "isto não é política")
    politicas = carregar_politicas(tmp_path)
    assert set(politicas) == {"mkt-powerdente", "outro"}


def test_diretorio_vazio_ok_e_inexistente_falha(tmp_path: Path) -> None:
    assert carregar_politicas(tmp_path) == {}
    with pytest.raises(PoliticaInvalida):
        carregar_politicas(tmp_path / "nao-existe")
