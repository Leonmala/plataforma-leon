"""Identificadores (JID) do WhatsApp: forma canônica e predicados.

Formas canônicas aceitas: ``numero@s.whatsapp.net``, ``n@lid`` e ``x@g.us``. O sufixo de dispositivo
(``:12``) é removido e ``@c.us`` vira ``@s.whatsapp.net``. Qualquer outra coisa é um JID inválido.
"""

import re

_USUARIO = re.compile(r"[A-Za-z0-9_.\-]+")
_DOMINIOS = frozenset({"s.whatsapp.net", "lid", "g.us"})
_ALIAS = {"c.us": "s.whatsapp.net"}


def canonico(jid: str) -> str:
    """Devolve o JID na forma canônica; levanta ``ValueError`` se não for um JID válido."""
    if not isinstance(jid, str):
        raise ValueError("JID inválido: esperado texto")
    usuario, arroba, dominio = jid.strip().partition("@")
    if not arroba or "@" in dominio:
        raise ValueError("JID inválido: falta '@' ou há mais de um")
    dominio = dominio.lower()
    dominio = _ALIAS.get(dominio, dominio)
    usuario = usuario.split(":", 1)[0]
    if dominio not in _DOMINIOS:
        raise ValueError("JID inválido: domínio desconhecido")
    if not _USUARIO.fullmatch(usuario):
        raise ValueError("JID inválido: parte do usuário vazia ou com caracteres não permitidos")
    return f"{usuario}@{dominio}"


def _dominio(jid: str) -> str | None:
    try:
        return canonico(jid).partition("@")[2]
    except ValueError:
        return None


def eh_grupo(jid: str) -> bool:
    """True se for JID de grupo (``@g.us``); JID inválido -> False."""
    return _dominio(jid) == "g.us"


def eh_lid(jid: str) -> bool:
    """True se for JID de LID (``@lid``); JID inválido -> False."""
    return _dominio(jid) == "lid"


def numero_de(jid: str) -> str | None:
    """Número (só dígitos) de um JID ``@s.whatsapp.net``; LID, grupo ou JID inválido -> None."""
    try:
        usuario, _, dominio = canonico(jid).partition("@")
    except ValueError:
        return None
    if dominio != "s.whatsapp.net" or not usuario.isdigit():
        return None
    return usuario
