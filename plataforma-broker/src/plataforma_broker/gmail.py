"""Gmail somente leitura: consulta montada SÓ da política, checagem dupla de cabeçalhos, corpo e cliente HTTP.

Duas travas independentes para o agente nunca ver e-mail fora dos domínios da política:
1. a consulta `q` enviada ao Gmail sempre começa com o filtro `{from:@d to:@d cc:@d ...}`; os termos do agente
   entram só como palavras isoladas entre aspas (sem operadores, parênteses, chaves, hífen nem dois-pontos);
2. cada mensagem devolvida só passa se algum endereço de From/To/Cc tiver exatamente um dos domínios da
   política (parse com email.utils.getaddresses). O que o Google devolver fora disso é descartado.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import html as html_stdlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from plataforma_broker.google_api import ApiGoogle
from plataforma_broker.google_auth import ContaGoogle, GoogleIndisponivel
from plataforma_broker.google_http import Transporte

FUSO = ZoneInfo("America/Sao_Paulo")
BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_CORPO = 20_000
MAX_PALAVRAS = 20
MAX_PALAVRA = 100
MAX_PROFUNDIDADE = 20
MAX_PARTES = 500
MAX_PARTE_BRUTA = 2_000_000
MAX_CABECALHO = 1000
MAX_TRECHO = 400
ID_GOOGLE = re.compile(r"[0-9a-f]{8,32}")
_NEUTRALIZAR = str.maketrans({c: " " for c in '"\\(){}:-'})
_OPERADORES = {"or", "and"}
_CABECALHOS_PEDIDOS = ("From", "To", "Cc", "Subject", "Date")


# --- consulta (G1) ---------------------------------------------------------------------------------------
def montar_filtro(dominios: Sequence[str]) -> str:
    """`{from:@d1 from:@d2 to:@d1 to:@d2 cc:@d1 cc:@d2}` (as chaves são OR no Gmail). Sem domínios = erro."""
    if not dominios:
        raise ValueError("sem domínios: não existe consulta aberta")
    return "{" + " ".join(f"{campo}:@{d}" for campo in ("from", "to", "cc") for d in dominios) + "}"


def sanitizar_termos(termos: str) -> str:
    """Palavras do agente viram `"p1" "p2"`: OR/AND, aspas, parênteses, chaves, hífen e `:` são removidos."""
    palavras = [p for p in termos.translate(_NEUTRALIZAR).split() if p.lower() not in _OPERADORES]
    return " ".join(f'"{p[:MAX_PALAVRA]}"' for p in palavras[:MAX_PALAVRAS])


def montar_q(dominios: Sequence[str], termos: str = "", apos_epoch: int | None = None) -> str:
    partes = [montar_filtro(dominios)]
    if apos_epoch is not None:
        partes.append(f"after:{int(apos_epoch)}")
    limpos = sanitizar_termos(termos)
    if limpos:
        partes.append(limpos)
    return " ".join(partes)


# --- cabeçalhos e checagem de domínio (G2) ---------------------------------------------------------------
def _valores(msg: Mapping[str, Any], nome: str) -> list[str]:
    payload = msg.get("payload")
    cabs = payload.get("headers") if isinstance(payload, dict) else None
    if not isinstance(cabs, list):
        return []
    alvo = nome.lower()
    return [
        c["value"]
        for c in cabs
        if isinstance(c, dict)
        and isinstance(c.get("name"), str)
        and c["name"].lower() == alvo
        and isinstance(c.get("value"), str)
    ]


def _dominios_dos_enderecos(valores: Iterable[str]) -> set[str]:
    saida: set[str] = set()
    for _nome, endereco in getaddresses(list(valores)):
        endereco = endereco.strip()
        if endereco.count("@") == 1 and not endereco.startswith("@") and not endereco.endswith("@"):
            saida.add(endereco.rpartition("@")[2].strip().lower())
    return saida


def mensagem_permitida(msg: Mapping[str, Any], dominios: Iterable[str]) -> bool:
    """Algum From/To/Cc tem exatamente (sem subdomínio) um dos domínios da política."""
    permitidos = {d.lower() for d in dominios}
    if not permitidos:
        return False
    for campo in ("From", "To", "Cc"):
        if _dominios_dos_enderecos(_valores(msg, campo)) & permitidos:
            return True
    return False


def _decodificar_rfc2047(valor: str) -> str:
    """Só para EXIBIÇÃO (nome e assunto). Nunca use antes da checagem de domínio: o addr-spec nunca vem
    codificado e decodificar antes deixaria um nome forjado (=?..?= com "<x@dominio>") virar endereço."""
    try:
        return str(make_header(decode_header(valor)))
    except (HeaderParseError, LookupError, UnicodeDecodeError, ValueError):
        return valor


def _texto_cabecalho(msg: Mapping[str, Any], nome: str) -> str:
    bruto = " ".join(" ".join(_valores(msg, nome)).split())
    return " ".join(_decodificar_rfc2047(bruto).split())[:MAX_CABECALHO]


def _data_iso(msg: Mapping[str, Any]) -> str | None:
    bruto = msg.get("internalDate")
    try:
        return datetime.fromtimestamp(int(str(bruto)) // 1000, FUSO).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return None


def resumo_da_mensagem(msg: Mapping[str, Any]) -> dict[str, Any]:
    trecho = msg.get("snippet")
    return {
        "id": msg.get("id"),
        "id_fio": msg.get("threadId"),
        "data": _data_iso(msg),
        "de": _texto_cabecalho(msg, "From"),
        "para": _texto_cabecalho(msg, "To"),
        "cc": _texto_cabecalho(msg, "Cc"),
        "assunto": _texto_cabecalho(msg, "Subject"),
        "trecho": " ".join(html_stdlib.unescape(trecho).split())[:MAX_TRECHO]
        if isinstance(trecho, str)
        else "",
    }


def mensagem_completa(msg: Mapping[str, Any]) -> dict[str, Any]:
    corpo = extrair_corpo(msg.get("payload"))
    return {
        **resumo_da_mensagem(msg),
        "corpo": corpo.texto,
        "anexos": corpo.anexos,
        "corpo_truncado": corpo.truncado,
    }


def data_ms(msg: Mapping[str, Any]) -> int:
    try:
        return int(str(msg.get("internalDate")))
    except ValueError:
        return 0


# --- HTML -> texto ------------------------------------------------------------------------------------------
_IGNORAR = {"script", "style", "head", "title", "noscript", "template"}
_BLOCOS = {
    "p", "div", "tr", "li", "ul", "ol", "table", "blockquote", "section", "article", "header", "footer",
    "h1", "h2", "h3", "h4", "h5", "h6", "pre", "hr", "form", "dl", "dt", "dd",
}  # fmt: skip
_ESQUEMAS_LINK = ("http://", "https://", "mailto:")


def _normalizar(texto: str) -> str:
    linhas = [" ".join(linha.split()) for linha in texto.replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(linhas)).strip()


class _HtmlTexto(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.partes: list[str] = []
        self._ignorar = 0
        self._links: list[tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _IGNORAR:
            self._ignorar += 1
        elif tag == "br" or tag in _BLOCOS:
            self.partes.append("\n")
        elif tag in ("td", "th"):
            self.partes.append(" ")
        elif tag == "a":
            href = next((v for k, v in attrs if k == "href" and v), "")
            href = (href or "").strip()
            self._links.append((href if href.lower().startswith(_ESQUEMAS_LINK) else "", len(self.partes)))

    def handle_endtag(self, tag: str) -> None:
        if tag in _IGNORAR:
            self._ignorar = max(0, self._ignorar - 1)
        elif tag in _BLOCOS:
            self.partes.append("\n")
        elif tag == "a" and self._links:
            href, inicio = self._links.pop()
            if not href:
                return
            texto = " ".join("".join(self.partes[inicio:]).split())
            if not texto:
                self.partes.append(href)
            elif texto.rstrip("/") != href.rstrip("/"):
                self.partes.append(f" ({href})")

    def handle_data(self, data: str) -> None:
        if not self._ignorar:
            self.partes.append(data)


def html_para_texto(html: str) -> str:
    """HTML -> texto simples (stdlib): sem imagens/scripts/estilos; links viram `texto (url)`."""
    parser = _HtmlTexto()
    try:
        parser.feed(html)
        parser.close()
        return _normalizar("".join(parser.partes))
    except Exception:  # noqa: BLE001  (HTML hostil: cai para a remoção bruta de tags, nunca levanta)
        return _normalizar(re.sub(r"<[^>]*>", " ", html))


# --- corpo -----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Corpo:
    texto: str
    anexos: list[str]
    truncado: bool


def _charset(parte: Mapping[str, Any]) -> str:
    cabs = parte.get("headers")
    if isinstance(cabs, list):
        for c in cabs:
            if isinstance(c, dict) and str(c.get("name", "")).lower() == "content-type":
                m = re.search(r"charset\s*=\s*\"?([\w.:-]+)", str(c.get("value", "")), re.IGNORECASE)
                if m:
                    try:
                        return codecs.lookup(m.group(1)).name
                    except LookupError:
                        break
    return "utf-8"


def _decodificar(parte: Mapping[str, Any]) -> str:
    corpo = parte.get("body")
    dados = corpo.get("data") if isinstance(corpo, dict) else None
    if not isinstance(dados, str) or not dados:
        return ""
    try:
        bruto = base64.urlsafe_b64decode(dados[:MAX_PARTE_BRUTA] + "=" * (-len(dados[:MAX_PARTE_BRUTA]) % 4))
    except (binascii.Error, ValueError):
        return ""
    return bruto.decode(_charset(parte), errors="replace")


def extrair_corpo(payload: Any, limite: int = MAX_CORPO) -> Corpo:
    plain: list[str] = []
    html: list[str] = []
    anexos: list[str] = []
    visitadas = 0
    pilha: list[tuple[Any, int]] = [(payload, 0)]
    while pilha:
        parte, nivel = pilha.pop()
        visitadas += 1
        if not isinstance(parte, dict) or nivel > MAX_PROFUNDIDADE or visitadas > MAX_PARTES:
            continue
        nome = parte.get("filename")
        if isinstance(nome, str) and nome:
            anexos.append(nome)
            continue
        mime = str(parte.get("mimeType", "")).lower()
        if mime == "text/plain":
            plain.append(_decodificar(parte))
        elif mime == "text/html":
            html.append(_decodificar(parte))
        filhas = parte.get("parts")
        if isinstance(filhas, list):
            pilha.extend((f, nivel + 1) for f in reversed(filhas))
    texto_plain = "\n\n".join(p.replace("\r\n", "\n").replace("\r", "\n").strip() for p in plain).strip()
    texto = texto_plain or "\n\n".join(html_para_texto(h) for h in html).strip()
    truncado = len(texto) > limite
    if truncado:
        texto = texto[:limite] + f"\n[... corpo truncado em {limite} caracteres]"
    return Corpo(texto, anexos, truncado)


# --- cliente HTTP -------------------------------------------------------------------------------------------
class ClienteGmail:
    """users.messages.list / messages.get / threads.get (userId=me), sobre o ApiGoogle (token + refresh)."""

    def __init__(self, conta: ContaGoogle, transporte: Transporte) -> None:
        self.api = ApiGoogle(conta, transporte)

    def _get(self, caminho: str, params: Sequence[tuple[str, str]]) -> dict[str, Any] | None:
        return self.api.get_json(f"{BASE}{caminho}", params)

    def listar_ids(self, q: str, limite: int) -> list[str]:
        dados = self._get("/messages", [("q", q), ("maxResults", str(limite))])
        if dados is None:
            raise GoogleIndisponivel("o Google respondeu com erro")
        brutas = dados.get("messages")
        saida: list[str] = []
        for item in brutas if isinstance(brutas, list) else []:
            mid = item.get("id") if isinstance(item, dict) else None
            if isinstance(mid, str) and ID_GOOGLE.fullmatch(mid) and mid not in saida:
                saida.append(mid)
        return saida

    def metadados(self, id_msg: str) -> dict[str, Any] | None:
        params = [("format", "metadata")] + [("metadataHeaders", h) for h in _CABECALHOS_PEDIDOS]
        return self._get(f"/messages/{quote(id_msg, safe='')}", params)

    def fio(self, id_fio: str) -> dict[str, Any] | None:
        return self._get(f"/threads/{quote(id_fio, safe='')}", [("format", "full")])
