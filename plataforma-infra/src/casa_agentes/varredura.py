"""Varredura de segredos e dados pessoais na planta inteira (repositório PÚBLICO).

Devolve só o NOME da regra e a linha; nunca o trecho achado (o log do CI também é público).
"""

from __future__ import annotations

import re

_EXEMPLOS = (
    "example.com",
    "example.org",
    "example.net",
    "exemplo.com",
    "exemplo.com.br",
    ".invalid",
    ".test",
    ".example",
)

_REGRAS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("chave_api", re.compile(r"\bsk-(?:ant-|or-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("token_github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("token_slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("chave_aws", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("chave_google", re.compile(r"\bAIza[A-Za-z0-9_-]{30,}")),
    ("chave_privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("bearer", re.compile(r"\bbearer\s+(?!\$\{)[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE)),
    (
        "atribuicao_segredo",
        re.compile(
            r"\b[\w-]*(?:api[_-]?key|token|secret|senha|password|passwd)[\w-]*\s*[:=]\s*[\"']?(?!\$\{)(?!<)[^\s\"'#]{12,}",
            re.IGNORECASE,
        ),
    ),
    (
        "sequencia_opaca",
        re.compile(r"\b(?=[A-Za-z0-9+/_-]*\d)(?=[A-Za-z0-9+/_-]*[A-Za-z])[A-Za-z0-9+/_-]{40,}={0,2}"),
    ),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")),
    ("jid", re.compile(r"\b\d{8,}(?::\d+)?@(?:s\.whatsapp\.net|g\.us|lid|c\.us)")),
    (
        "telefone",
        re.compile(
            r"(?<![\w.])(?:\+|00)\d{2}[\s.-]?\(?\d{2}\)?[\s.-]?9?\d{4}[\s.-]?\d{4}\b|\(\d{2}\)\s?9?\d{4}-?\d{4}"
        ),
    ),
    ("cpf", re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")),
    ("cnpj", re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b")),
)
_EMAIL = dict(_REGRAS)["email"]


def _email_real(linha: str) -> bool:
    """E-mail que não é de exemplo (example.*, .invalid, .test) nem a parte de um JID."""
    for achado in _EMAIL.finditer(linha):
        dominio = achado.group(0).rsplit("@", 1)[1].lower()
        if not any(
            dominio == e.lstrip(".") or dominio.endswith(e if e.startswith(".") else "." + e)
            for e in _EXEMPLOS
        ):
            return True
    return False


def varrer(texto: str) -> list[tuple[int, str]]:
    """Lista (linha 1-based, regra) de cada achado; vazia = limpo."""
    achados: list[tuple[int, str]] = []
    for numero, linha in enumerate(texto.splitlines(), start=1):
        for nome, padrao in _REGRAS:
            if nome == "email":
                if _email_real(linha):
                    achados.append((numero, nome))
            elif padrao.search(linha):
                achados.append((numero, nome))
    return achados
