"""Política: chave opcional `escrita` e `gmail.dominios` (contrato A do MVP de envio)."""

from __future__ import annotations

from pathlib import Path

import pytest

from plataforma_broker.politica import PoliticaInvalida, carregar_politica

COMPLETA = """\
agente: mkt
ferramentas: [wa_conversas, wa_enviar, mail_enviar, minhas_pendentes]
whatsapp:
  grupos_com_privados_por_nome: ["Power Communication"]
escrita:
  whatsapp: true
  email: true
gmail:
  dominios: ["exemplo.com", "outro.exemplo.org"]
"""


def _gravar(pasta: Path, texto: str, nome: str = "mkt.yaml") -> Path:
    arq = pasta / nome
    arq.write_text(texto, encoding="utf-8")
    return arq


def test_politica_de_escrita_carrega(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, COMPLETA))
    assert p.escrita_whatsapp is True and p.escrita_email is True
    assert p.gmail_dominios == ("exemplo.com", "outro.exemplo.org")
    assert {"wa_enviar", "mail_enviar", "minhas_pendentes"} <= set(p.ferramentas)


def test_dominio_com_maiuscula_e_invalido_na_versao_do_gmail(tmp_path: Path) -> None:
    # a validação de `gmail.dominios` é a do módulo Gmail (estrita): não normaliza maiúsculas
    texto = COMPLETA.replace('"exemplo.com"', '"Exemplo.com"')
    with pytest.raises(PoliticaInvalida, match="gmail.dominios"):
        carregar_politica(_gravar(tmp_path, texto))


def test_sem_escrita_o_padrao_e_negar(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, "agente: mkt\nferramentas: [wa_search]\n"))
    assert p.escrita_whatsapp is False and p.escrita_email is False and p.gmail_dominios == ()


def test_wa_enviar_sem_chave_whatsapp_e_invalida(tmp_path: Path) -> None:
    texto = "agente: mkt\nferramentas: [wa_enviar]\nescrita:\n  email: true\n"
    with pytest.raises(PoliticaInvalida, match="wa_enviar"):
        carregar_politica(_gravar(tmp_path, texto))
    with pytest.raises(PoliticaInvalida, match="wa_enviar"):
        carregar_politica(_gravar(tmp_path, "agente: mkt\nferramentas: [wa_enviar]\n"))


def test_wa_enviar_com_chave_false_e_invalida(tmp_path: Path) -> None:
    texto = "agente: mkt\nferramentas: [wa_enviar]\nescrita:\n  whatsapp: false\n"
    with pytest.raises(PoliticaInvalida, match="wa_enviar"):
        carregar_politica(_gravar(tmp_path, texto))


def test_mail_enviar_sem_chave_email_e_invalida(tmp_path: Path) -> None:
    texto = "agente: mkt\nferramentas: [mail_enviar]\nescrita:\n  whatsapp: true\n"
    with pytest.raises(PoliticaInvalida, match="mail_enviar"):
        carregar_politica(_gravar(tmp_path, texto))


def test_escrita_ligada_sem_listar_a_ferramenta_e_valida(tmp_path: Path) -> None:
    texto = "agente: mkt\nferramentas: [wa_search]\nescrita:\n  whatsapp: true\n  email: true\n"
    p = carregar_politica(_gravar(tmp_path, texto))
    assert p.escrita_whatsapp and p.escrita_email


def test_minhas_pendentes_nao_exige_chave(tmp_path: Path) -> None:
    p = carregar_politica(_gravar(tmp_path, "agente: mkt\nferramentas: [minhas_pendentes]\n"))
    assert p.ferramentas == ("minhas_pendentes",)


@pytest.mark.parametrize(
    "bloco",
    [
        "escrita:\n  whatsapp: 'sim'\n",  # só booleano
        "escrita:\n  whatsapp: 1\n",
        "escrita:\n  sms: true\n",  # chave desconhecida
        "escrita: [whatsapp]\n",  # tem de ser mapa
        "gmail:\n  dominios: exemplo.com\n",  # lista
        "gmail:\n  dominios: ['@exemplo.com']\n",
        "gmail:\n  dominios: ['*.exemplo.com']\n",
        "gmail:\n  dominios: ['a@exemplo.com']\n",
        "gmail:\n  dominios: ['semponto']\n",
        "gmail:\n  dominios: ['exemplo .com']\n",
        "gmail:\n  extra: 1\n",
    ],
)
def test_blocos_invalidos(tmp_path: Path, bloco: str) -> None:
    with pytest.raises(PoliticaInvalida):
        carregar_politica(_gravar(tmp_path, "agente: mkt\nferramentas: [wa_search]\n" + bloco))
