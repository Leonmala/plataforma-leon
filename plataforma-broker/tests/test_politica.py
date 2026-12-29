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


# --- Gmail (somente leitura) -----------------------------------------------------------------------------
GMAIL_OK = """\
agente: mkt-powerdente
ferramentas: [wa_conversas, wa_search, wa_thread, mail_search, mail_thread]
gmail:
  dominios: ["powerdent.com.br", "auaha.com.br"]
"""


def test_gmail_com_dominios_carrega(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, "mkt-powerdente.yaml", GMAIL_OK))
    assert p.gmail_dominios == ("powerdent.com.br", "auaha.com.br")
    assert {"mail_search", "mail_thread"} <= set(p.ferramentas)


def test_gmail_ausente_significa_nenhum_email(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, "x.yaml", "agente: x\nferramentas: [wa_search]\n"))
    assert p.gmail_dominios == ()


def test_gmail_declarado_sem_ferramenta_mail_e_aceito_mas_nao_da_acesso(tmp_path: Path) -> None:
    texto = "agente: x\nferramentas: [wa_search]\ngmail:\n  dominios: [powerdent.com.br]\n"
    p = carregar_politica(_gravar(tmp_path, "x.yaml", texto))
    assert "mail_search" not in p.ferramentas and p.gmail_dominios == ("powerdent.com.br",)


def _gmail(dominios: str, ferramentas: str = "[mail_search]") -> str:
    return f"agente: x\nferramentas: {ferramentas}\ngmail:\n  dominios: {dominios}\n"


GMAIL_INVALIDAS = {
    "mail_sem_gmail": "agente: x\nferramentas: [mail_search]\n",
    "mail_thread_sem_gmail": "agente: x\nferramentas: [mail_thread, wa_search]\n",
    "gmail_vazio": "agente: x\nferramentas: [mail_search]\ngmail: {}\n",
    "gmail_nao_mapa": "agente: x\nferramentas: [mail_search]\ngmail: [powerdent.com.br]\n",
    "gmail_chave_desconhecida": (
        "agente: x\nferramentas: [mail_search]\ngmail:\n  dominios: [a.com]\n  tudo: true\n"
    ),
    "dominios_lista_vazia": _gmail("[]"),
    "dominios_nao_lista": _gmail("powerdent.com.br"),
    "dominio_nao_texto": _gmail("[1]"),
    "dominio_com_arroba": _gmail('["@powerdent.com.br"]'),
    "dominio_email": _gmail('["a@powerdent.com.br"]'),
    "dominio_curinga": _gmail('["*.powerdent.com.br"]'),
    "dominio_curinga_total": _gmail('["*"]'),
    "dominio_maiusculo": _gmail('["Powerdent.com.br"]'),
    "dominio_sem_ponto": _gmail("[localhost]"),
    "dominio_com_espaco": _gmail('["power dent.com.br"]'),
    "dominio_ponto_final": _gmail('["powerdent.com.br."]'),
    "dominio_ponto_inicial": _gmail('[".powerdent.com.br"]'),
    "dominio_ponto_duplo": _gmail('["powerdent..com.br"]'),
    "dominio_hifen_na_ponta": _gmail('["-powerdent.com.br"]'),
    "dominio_com_barra": _gmail('["powerdent.com.br/x"]'),
    "dominio_com_aspas": _gmail("['power\"dent.com.br']"),
    "dominio_com_chaves": _gmail('["{a}.com"]'),
    "dominio_com_dois_pontos": _gmail('["a:b.com"]'),
    "dominio_unicode": _gmail('["pówerdent.com.br"]'),
    "dominio_vazio": _gmail("['']"),
    "dominio_longo_demais": _gmail('["' + "a" * 64 + '.com.br"]'),
    "dominios_demais": _gmail("[" + ", ".join(f"d{i}.com.br" for i in range(21)) + "]"),
    "dominios_duplicados": _gmail("[powerdent.com.br, powerdent.com.br]"),
    "ferramenta_mail_send": "agente: x\nferramentas: [mail_send]\ngmail:\n  dominios: [a.com]\n",
}


@pytest.mark.parametrize("caso", sorted(GMAIL_INVALIDAS))
def test_gmail_invalido_levanta(tmp_path: Path, caso: str) -> None:
    with pytest.raises(PoliticaInvalida):
        carregar_politica(_gravar(tmp_path, "x.yaml", GMAIL_INVALIDAS[caso]))


def test_politica_real_do_mkt_powerdente_e_so_leitura_ate_o_chip() -> None:
    real = Path(__file__).resolve().parents[2] / "plataforma-infra" / "deploy" / "politicas"
    p = carregar_politicas(real)["mkt-powerdente"]
    leitura = {"wa_conversas", "wa_search", "wa_thread", "mail_search", "mail_thread"}
    vault = {"vault_listar", "vault_ler", "vault_buscar", "vault_escrever"}
    assert set(p.ferramentas) == leitura | vault  # o vault é interno do agente: não envia nada para fora
    assert p.vault_escrita is True and p.vault_limite_mb == 50
    assert p.escrita_whatsapp is False and p.escrita_email is False
    assert p.gmail_dominios == ("pdhb.com.br", "auaha.com.br")
    assert p.grupos_com_privados_por_nome == ("Power Communication",)
