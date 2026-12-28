"""Armazém do broker: SQLite + FTS5, ingest de eventos do WhatsApp, política por conversa e esquecer.

Só biblioteca padrão. Guarda apenas texto/legenda (mídia nunca). Um escritor (o ingest) e leitores
concorrentes: WAL + busy_timeout. Todas as consultas de leitura recebem o conjunto de conversas
``permitidos`` e nunca devolvem linha de fora dele.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Any

from .jid import canonico, eh_grupo, eh_lid, numero_de

MAX_TERMOS = 20
LIMITE_BUSCA_MAX = 50
LIMITE_THREAD_MAX = 100
TIPOS_MSG = frozenset(
    {
        "texto",
        "imagem",
        "audio",
        "video",
        "documento",
        "figurinha",
        "contato",
        "localizacao",
        "enquete",
        "outro",
    }
)
ORIGENS = frozenset({"tempo_real", "historico"})
_TS_MAX = 10**11  # acima disso é quase certamente milissegundos

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    jid TEXT PRIMARY KEY,
    nome TEXT,
    grupo INTEGER NOT NULL DEFAULT 0,
    excluido INTEGER NOT NULL DEFAULT 0,
    criado_em INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pessoas (
    id INTEGER PRIMARY KEY,
    numero TEXT UNIQUE,
    lid TEXT UNIQUE,
    nome_visto TEXT
);
CREATE TABLE IF NOT EXISTS mensagens (
    id INTEGER PRIMARY KEY,
    msg_id TEXT NOT NULL,
    chat_jid TEXT NOT NULL REFERENCES chats(jid),
    pessoa_id INTEGER REFERENCES pessoas(id) ON DELETE SET NULL,
    de_mim INTEGER NOT NULL DEFAULT 0,
    ts INTEGER NOT NULL,
    tipo TEXT NOT NULL DEFAULT 'texto',
    texto TEXT NOT NULL DEFAULT '',
    citada_id TEXT,
    editada INTEGER NOT NULL DEFAULT 0,
    apagada INTEGER NOT NULL DEFAULT 0,
    origem TEXT NOT NULL DEFAULT 'tempo_real',
    UNIQUE (chat_jid, msg_id)
);
CREATE INDEX IF NOT EXISTS ix_mensagens_chat_ts ON mensagens(chat_jid, ts);
CREATE INDEX IF NOT EXISTS ix_mensagens_pessoa ON mensagens(pessoa_id);
CREATE VIRTUAL TABLE IF NOT EXISTS mensagens_fts USING fts5(
    texto, content='mensagens', content_rowid='rowid', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS mensagens_ai AFTER INSERT ON mensagens BEGIN
    INSERT INTO mensagens_fts(rowid, texto) VALUES (new.rowid, new.texto);
END;
CREATE TRIGGER IF NOT EXISTS mensagens_ad AFTER DELETE ON mensagens BEGIN
    INSERT INTO mensagens_fts(mensagens_fts, rowid, texto) VALUES ('delete', old.rowid, old.texto);
END;
CREATE TRIGGER IF NOT EXISTS mensagens_au AFTER UPDATE OF texto ON mensagens BEGIN
    INSERT INTO mensagens_fts(mensagens_fts, rowid, texto) VALUES ('delete', old.rowid, old.texto);
    INSERT INTO mensagens_fts(rowid, texto) VALUES (new.rowid, new.texto);
END;
CREATE TABLE IF NOT EXISTS membros (
    grupo_jid TEXT NOT NULL,
    pessoa INTEGER NOT NULL REFERENCES pessoas(id) ON DELETE CASCADE,
    admin INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (grupo_jid, pessoa)
);
CREATE TABLE IF NOT EXISTS exclusoes (jid TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS exclusoes_nome (nome_normalizado TEXT PRIMARY KEY);
INSERT OR IGNORE INTO exclusoes_nome(nome_normalizado) VALUES ('aprovacoes');
PRAGMA user_version = 1;
"""


# --------------------------------------------------------------------------- utilidades


def normalizar_nome(nome: str) -> str:
    """Nome sem acento, sem caixa e com espaços colapsados (comparação de grupos excluídos)."""
    decomposto = unicodedata.normalize("NFKD", nome)
    sem_acento = "".join(c for c in decomposto if not unicodedata.combining(c))
    return " ".join(sem_acento.casefold().split())


def fts_literal(q: str) -> str:
    """Transforma texto livre em consulta FTS5 literal: cada termo entre aspas, sem operadores.

    Termos separados por espaço, ``"`` removido, vazios descartados, E implícito. Mais de 20 termos
    levanta ``ValueError``; entrada sem termos devolve ``''``.
    """
    termos: list[str] = []
    for bruto in q.replace("\x00", "").split():
        termo = bruto.replace('"', "")
        if termo:
            termos.append(f'"{termo}"')
    if len(termos) > MAX_TERMOS:
        raise ValueError(f"busca com mais de {MAX_TERMOS} termos")
    return " ".join(termos)


def _json(itens: Iterable[object]) -> str:
    return json.dumps(list(itens))


def _jid_numero(numero: str) -> str:
    return f"{numero}@s.whatsapp.net"


def _preferida(formas: Iterable[str]) -> str:
    """Forma de exibição de uma conversa: a de número antes da de LID."""
    return min(formas, key=lambda j: (eh_lid(j), j))


def _jids_pessoa(numero: str | None, lid: str | None) -> set[str]:
    jids: set[str] = set()
    if numero:
        jids.add(_jid_numero(numero))
    if lid:
        jids.add(lid)
    return jids


def _numero_dono(valor: str | None) -> str | None:
    if valor is None:
        return None
    if "@" in valor:
        numero = numero_de(valor)
    else:
        digitos = valor.strip().lstrip("+")
        numero = digitos if digitos.isascii() and digitos.isdigit() else None
    if numero is None:
        raise ValueError("dono_numero inválido: informe só o número (dígitos)")
    return numero


# --------------------------------------------------------------------------- eventos


class EventoInvalido(ValueError):
    """Evento malformado; ``indice`` é a posição dele no lote."""

    def __init__(self, indice: int, motivo: str = "evento malformado") -> None:
        super().__init__(f"evento {indice} inválido: {motivo}")
        self.indice = indice
        self.motivo = motivo


@dataclass(frozen=True)
class _Pessoa:
    numero: str | None = None
    lid: str | None = None
    nome: str | None = None

    @property
    def vazia(self) -> bool:
        return self.numero is None and self.lid is None


@dataclass(frozen=True)
class _EvChat:
    jid: str
    nome: str | None
    grupo: bool


@dataclass(frozen=True)
class _Membro:
    pessoa: _Pessoa
    admin: bool


@dataclass(frozen=True)
class _EvMembros:
    jid: str
    membros: tuple[_Membro, ...]


@dataclass(frozen=True)
class _EvPessoa:
    pessoa: _Pessoa


@dataclass(frozen=True)
class _EvMensagem:
    msg_id: str
    chat_jid: str
    de_mim: bool
    ts: int
    remetente: _Pessoa | None
    tipo_msg: str
    texto: str
    citada_id: str | None
    origem: str


@dataclass(frozen=True)
class _EvEdicao:
    msg_id: str
    chat_jid: str
    texto: str


@dataclass(frozen=True)
class _EvApagada:
    msg_id: str
    chat_jid: str


_Evento = _EvChat | _EvMembros | _EvPessoa | _EvMensagem | _EvEdicao | _EvApagada


def _texto_opcional(d: dict[str, object], campo: str, i: int) -> str | None:
    v = d.get(campo)
    if v is None:
        return None
    if not isinstance(v, str):
        raise EventoInvalido(i, f"'{campo}' deve ser texto")
    return v


def _texto_obrigatorio(d: dict[str, object], campo: str, i: int) -> str:
    v = _texto_opcional(d, campo, i)
    if v is None:
        raise EventoInvalido(i, f"'{campo}' é obrigatório")
    return v


def _id_obrigatorio(d: dict[str, object], campo: str, i: int) -> str:
    v = _texto_obrigatorio(d, campo, i).strip()
    if not v or len(v) > 256:
        raise EventoInvalido(i, f"'{campo}' vazio ou grande demais")
    return v


def _bool(d: dict[str, object], campo: str, i: int, padrao: bool) -> bool:
    v = d.get(campo)
    if v is None:
        return padrao
    if not isinstance(v, bool):
        raise EventoInvalido(i, f"'{campo}' deve ser booleano")
    return v


def _ts(d: dict[str, object], campo: str, i: int, *, obrigatorio: bool) -> int | None:
    v = d.get(campo)
    if v is None and not obrigatorio:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < _TS_MAX:
        raise EventoInvalido(i, f"'{campo}' deve ser inteiro em segundos")
    return v


def _jid_do_evento(d: dict[str, object], campo: str, i: int) -> str:
    v = _texto_obrigatorio(d, campo, i)
    try:
        return canonico(v)
    except ValueError as exc:
        raise EventoInvalido(i, f"'{campo}' não é um JID válido") from exc


def _numero_do_evento(v: object, i: int) -> str | None:
    if v is None or v == "":
        return None
    if not isinstance(v, str):
        raise EventoInvalido(i, "'numero' deve ser texto")
    s = v.strip().lstrip("+")
    if not (s.isascii() and s.isdigit() and 3 <= len(s) <= 20):
        raise EventoInvalido(i, "'numero' deve ter só dígitos")
    return s


def _lid_do_evento(v: object, i: int) -> str | None:
    if v is None or v == "":
        return None
    if not isinstance(v, str):
        raise EventoInvalido(i, "'lid' deve ser texto")
    s = v.strip()
    if "@" not in s:
        if not (s.isascii() and s.isdigit() and len(s) <= 30):
            raise EventoInvalido(i, "'lid' inválido")
        return f"{s}@lid"
    try:
        c = canonico(s)
    except ValueError as exc:
        raise EventoInvalido(i, "'lid' inválido") from exc
    if not eh_lid(c):
        raise EventoInvalido(i, "'lid' deve terminar em @lid")
    return c


def _pessoa_do_evento(d: dict[str, object], i: int) -> _Pessoa:
    numero = _numero_do_evento(d.get("numero"), i)
    lid = _lid_do_evento(d.get("lid"), i)
    jid = d.get("jid")
    if jid is not None and jid != "":
        if not isinstance(jid, str):
            raise EventoInvalido(i, "'jid' deve ser texto")
        try:
            c = canonico(jid)
        except ValueError as exc:
            raise EventoInvalido(i, "'jid' não é um JID válido") from exc
        if eh_grupo(c):
            raise EventoInvalido(i, "'jid' de pessoa não pode ser grupo")
        n_jid = numero_de(c)
        l_jid = c if eh_lid(c) else None
        if (n_jid and numero and n_jid != numero) or (l_jid and lid and l_jid != lid):
            raise EventoInvalido(i, "'jid' contradiz 'numero'/'lid'")
        numero = numero or n_jid
        lid = lid or l_jid
    nome = _texto_opcional(d, "nome", i)
    nome = nome.strip() if nome and nome.strip() else None
    return _Pessoa(numero, lid, nome)


def _validar(bruto: object, i: int) -> _Evento:
    if not isinstance(bruto, dict):
        raise EventoInvalido(i, "evento deve ser um objeto")
    d: dict[str, object] = {str(k): v for k, v in bruto.items()}
    tipo = d.get("tipo")
    if tipo == "chat":
        jid = _jid_do_evento(d, "chat_jid", i)
        _bool(d, "grupo", i, eh_grupo(jid))
        nome = _texto_opcional(d, "nome", i)
        return _EvChat(jid, nome.strip() if nome and nome.strip() else None, eh_grupo(jid))
    if tipo == "membros":
        jid = _jid_do_evento(d, "chat_jid", i)
        if not eh_grupo(jid):
            raise EventoInvalido(i, "'membros' exige chat_jid de grupo")
        lista = d.get("membros")
        if not isinstance(lista, list):
            raise EventoInvalido(i, "'membros' deve ser uma lista")
        membros: list[_Membro] = []
        for m in lista:
            if not isinstance(m, dict):
                raise EventoInvalido(i, "cada membro deve ser um objeto")
            md: dict[str, object] = {str(k): v for k, v in m.items()}
            pessoa = _pessoa_do_evento(md, i)
            if pessoa.vazia:
                raise EventoInvalido(i, "membro sem jid/numero/lid")
            membros.append(_Membro(pessoa, _bool(md, "admin", i, False)))
        return _EvMembros(jid, tuple(membros))
    if tipo == "pessoa":
        pessoa = _pessoa_do_evento(d, i)
        if pessoa.vazia:
            raise EventoInvalido(i, "pessoa sem numero/lid")
        return _EvPessoa(pessoa)
    if tipo == "mensagem":
        remetente_bruto = d.get("remetente")
        remetente: _Pessoa | None = None
        if remetente_bruto is not None:
            if not isinstance(remetente_bruto, dict):
                raise EventoInvalido(i, "'remetente' deve ser um objeto")
            remetente = _pessoa_do_evento({str(k): v for k, v in remetente_bruto.items()}, i)
        tipo_msg = _texto_opcional(d, "tipo_msg", i) or "texto"
        if tipo_msg not in TIPOS_MSG:
            raise EventoInvalido(i, "'tipo_msg' desconhecido")
        origem = _texto_opcional(d, "origem", i) or "tempo_real"
        if origem not in ORIGENS:
            raise EventoInvalido(i, "'origem' desconhecida")
        ts = _ts(d, "ts", i, obrigatorio=True)
        if ts is None:  # pragma: no cover - _ts já levanta
            raise EventoInvalido(i, "'ts' é obrigatório")
        citada = _texto_opcional(d, "citada_id", i)
        return _EvMensagem(
            msg_id=_id_obrigatorio(d, "msg_id", i),
            chat_jid=_jid_do_evento(d, "chat_jid", i),
            de_mim=_bool(d, "de_mim", i, False),
            ts=ts,
            remetente=remetente,
            tipo_msg=tipo_msg,
            texto=_texto_opcional(d, "texto", i) or "",
            citada_id=citada or None,
            origem=origem,
        )
    if tipo == "edicao":
        _ts(d, "ts", i, obrigatorio=False)
        if "texto" not in d:  # o campo é obrigatório; null é aceito (edição sem texto)
            raise EventoInvalido(i, "'texto' é obrigatório")
        return _EvEdicao(
            _id_obrigatorio(d, "msg_id", i),
            _jid_do_evento(d, "chat_jid", i),
            (_texto_opcional(d, "texto", i) or ""),  # edição sem texto chega como null do arquivador
        )
    if tipo == "apagada":
        return _EvApagada(_id_obrigatorio(d, "msg_id", i), _jid_do_evento(d, "chat_jid", i))
    raise EventoInvalido(i, "'tipo' desconhecido")


def _contraparte(chat_jid: str, rem: _Pessoa | None) -> _Pessoa:
    """Em conversa privada, quem fala (se não for o Leon) é a própria pessoa do chat."""
    base_num = numero_de(chat_jid)
    base_lid = chat_jid if eh_lid(chat_jid) else None
    if rem is None or rem.vazia:
        return _Pessoa(base_num, base_lid, rem.nome if rem else None)
    conflito = bool(base_num and rem.numero and base_num != rem.numero) or bool(
        base_lid and rem.lid and base_lid != rem.lid
    )
    if conflito:
        return _Pessoa(base_num, base_lid, None)
    return _Pessoa(base_num or rem.numero, base_lid or rem.lid, rem.nome)


# --------------------------------------------------------------------------- armazém


class Armazem:
    """Banco SQLite do arquivo do WhatsApp. Seguro para uso por várias threads (lock interno)."""

    def __init__(self, caminho: str, dono_numero: str | None = None) -> None:
        self.ultimos_avisos: list[str] = []
        self._dono = _numero_dono(dono_numero)
        self._lock = threading.RLock()
        if caminho != ":memory:" and not caminho.startswith("file:") and not os.path.exists(caminho):
            os.close(os.open(caminho, os.O_CREAT | os.O_WRONLY, 0o600))
        self._con = sqlite3.connect(caminho, isolation_level=None, check_same_thread=False, timeout=5.0)
        self._con.execute("PRAGMA busy_timeout=5000")
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=NORMAL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.executescript(_SCHEMA)

    # ---- infraestrutura

    def __enter__(self) -> Armazem:
        return self

    def __exit__(
        self, tipo: type[BaseException] | None, valor: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.fechar()

    def fechar(self) -> None:
        with self._lock:
            self._con.close()

    @contextmanager
    def _tx(self) -> Iterator[None]:
        with self._lock:
            self._con.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._con.execute("ROLLBACK")
                raise
            self._con.execute("COMMIT")

    def _todas(self, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
        return self._con.execute(sql, params).fetchall()

    def _uma(self, sql: str, params: tuple[object, ...] = ()) -> tuple[Any, ...] | None:
        linha: tuple[Any, ...] | None = self._con.execute(sql, params).fetchone()
        return linha

    def _agora(self) -> int:
        return int(time.time())

    # ---- identidade e exclusões

    def _formas(self, jid: str) -> set[str]:
        """As formas (número/LID) da mesma conversa; grupo -> ele mesmo."""
        formas = {jid}
        if eh_grupo(jid):
            return formas
        numero = numero_de(jid)
        lid = jid if eh_lid(jid) else None
        for n, li in self._todas(
            "SELECT numero, lid FROM pessoas WHERE (numero IS NOT NULL AND numero = ?)"
            " OR (lid IS NOT NULL AND lid = ?)",
            (numero, lid),
        ):
            formas |= _jids_pessoa(n, li)
        return formas

    def _excl_jids(self) -> set[str]:
        """Todos os JIDs excluídos (tabela, marcados em chats e grupos de nome excluído)."""
        excl = {r[0] for r in self._todas("SELECT jid FROM exclusoes")}
        excl |= {r[0] for r in self._todas("SELECT jid FROM chats WHERE excluido = 1")}
        nomes = {r[0] for r in self._todas("SELECT nome_normalizado FROM exclusoes_nome")}
        for jid, nome in self._todas("SELECT jid, nome FROM chats WHERE grupo = 1 AND nome IS NOT NULL"):
            if normalizar_nome(nome) in nomes:
                excl.add(jid)
        return excl

    def _chat_excluido(self, jid: str) -> bool:
        formas = _json(self._formas(jid))
        if self._uma(
            "SELECT 1 FROM exclusoes WHERE jid IN (SELECT value FROM json_each(?)) LIMIT 1", (formas,)
        ):
            return True
        if self._uma(
            "SELECT 1 FROM chats WHERE excluido = 1 AND jid IN (SELECT value FROM json_each(?)) LIMIT 1",
            (formas,),
        ):
            return True
        if eh_grupo(jid):
            linha = self._uma("SELECT nome FROM chats WHERE jid = ?", (jid,))
            if linha and linha[0] is not None:
                nomes = {r[0] for r in self._todas("SELECT nome_normalizado FROM exclusoes_nome")}
                return normalizar_nome(linha[0]) in nomes
        return False

    def _pessoa_excluida(self, p: _Pessoa) -> bool:
        jids: set[str] = set()
        for jid in _jids_pessoa(p.numero, p.lid):
            jids |= self._formas(jid)
        if not jids:
            return False
        return (
            self._uma(
                "SELECT 1 FROM exclusoes WHERE jid IN (SELECT value FROM json_each(?)) LIMIT 1",
                (_json(jids),),
            )
            is not None
        )

    def _efetivos(self, permitidos: set[str]) -> set[str]:
        """``permitidos`` canônicos, menos qualquer exclusão (nunca amplia)."""
        excl = self._excl_jids()
        efetivos: set[str] = set()
        for bruto in permitidos:
            try:
                jid = canonico(bruto)
            except ValueError:
                continue
            if jid in excl or self._formas(jid) & excl:
                continue
            efetivos.add(jid)
        return efetivos

    # ---- pessoas

    def _upsert_pessoa(self, p: _Pessoa) -> int | None:
        if p.vazia:
            return None
        por_num = self._uma("SELECT id, lid FROM pessoas WHERE numero = ?", (p.numero,)) if p.numero else None
        por_lid = self._uma("SELECT id, numero FROM pessoas WHERE lid = ?", (p.lid,)) if p.lid else None
        if por_num and por_lid:
            pid = int(por_num[0])
            lid_id = int(por_lid[0])
            if pid != lid_id and por_num[1] is None and por_lid[1] is None:
                self._mesclar(destino=pid, origem=lid_id)
                self._con.execute("UPDATE pessoas SET lid = ? WHERE id = ?", (p.lid, pid))
            # linhas incompatíveis (cada uma já tem a outra forma): não liga, para não misturar pessoas
        elif por_num:
            pid = int(por_num[0])
            if p.lid and por_num[1] is None:
                self._con.execute("UPDATE pessoas SET lid = ? WHERE id = ?", (p.lid, pid))
        elif por_lid:
            pid = int(por_lid[0])
            if p.numero and por_lid[1] is None:
                self._con.execute("UPDATE pessoas SET numero = ? WHERE id = ?", (p.numero, pid))
        else:
            cur = self._con.execute("INSERT INTO pessoas(numero, lid) VALUES (?, ?)", (p.numero, p.lid))
            pid = int(cur.lastrowid or 0)
        if p.nome:
            self._con.execute("UPDATE pessoas SET nome_visto = ? WHERE id = ?", (p.nome, pid))
        return pid

    def _mesclar(self, destino: int, origem: int) -> None:
        self._con.execute("UPDATE mensagens SET pessoa_id = ? WHERE pessoa_id = ?", (destino, origem))
        self._con.execute("UPDATE OR IGNORE membros SET pessoa = ? WHERE pessoa = ?", (destino, origem))
        self._con.execute("DELETE FROM membros WHERE pessoa = ?", (origem,))
        self._con.execute(
            "UPDATE pessoas SET nome_visto = (SELECT nome_visto FROM pessoas WHERE id = ?)"
            " WHERE id = ? AND nome_visto IS NULL",
            (origem, destino),
        )
        self._con.execute("DELETE FROM pessoas WHERE id = ?", (origem,))

    def _ids_dono(self) -> set[int]:
        if self._dono is None:
            return set()
        return {int(r[0]) for r in self._todas("SELECT id FROM pessoas WHERE numero = ?", (self._dono,))}

    # ---- ingest

    def aplicar_eventos(self, eventos: list[dict[str, object]]) -> tuple[int, int]:
        """Valida o lote inteiro; se tudo ok grava numa transação. Devolve (aceitos, ignorados)."""
        validados = [_validar(e, i) for i, e in enumerate(eventos)]
        aceitos = ignorados = 0
        with self._tx():
            for ev in validados:
                if self._aplicar(ev):
                    aceitos += 1
                else:
                    ignorados += 1
        return aceitos, ignorados

    def _aplicar(self, ev: _Evento) -> bool:
        if isinstance(ev, _EvChat):
            return self._ev_chat(ev)
        if isinstance(ev, _EvMembros):
            return self._ev_membros(ev)
        if isinstance(ev, _EvPessoa):
            if self._pessoa_excluida(ev.pessoa):
                return False
            self._upsert_pessoa(ev.pessoa)
            return True
        if isinstance(ev, _EvMensagem):
            return self._ev_mensagem(ev)
        if isinstance(ev, _EvEdicao):
            return self._ev_edicao(ev)
        return self._ev_apagada(ev)

    def _garantir_chat(self, jid: str, nome: str | None = None) -> None:
        self._con.execute(
            "INSERT INTO chats(jid, nome, grupo, excluido, criado_em) VALUES (?, ?, ?, 0, ?)"
            " ON CONFLICT(jid) DO UPDATE SET nome = COALESCE(excluded.nome, chats.nome)",
            (jid, nome, 1 if eh_grupo(jid) else 0, self._agora()),
        )

    def _ev_chat(self, ev: _EvChat) -> bool:
        if self._chat_excluido(ev.jid):
            return False
        if ev.grupo and ev.nome:
            nomes = {r[0] for r in self._todas("SELECT nome_normalizado FROM exclusoes_nome")}
            if normalizar_nome(ev.nome) in nomes:
                # grupo (re)nomeado para um nome excluído: apaga o que houver e passa a barrar por JID
                self._purgar({ev.jid})
                self._con.execute("INSERT OR IGNORE INTO exclusoes(jid) VALUES (?)", (ev.jid,))
                return False
        self._garantir_chat(ev.jid, ev.nome)
        return True

    def _ev_membros(self, ev: _EvMembros) -> bool:
        if self._chat_excluido(ev.jid):
            return False
        self._garantir_chat(ev.jid)
        self._con.execute("DELETE FROM membros WHERE grupo_jid = ?", (ev.jid,))
        for m in ev.membros:
            if self._pessoa_excluida(m.pessoa):
                continue
            pid = self._upsert_pessoa(m.pessoa)
            if pid is not None:
                self._con.execute(
                    "INSERT OR IGNORE INTO membros(grupo_jid, pessoa, admin) VALUES (?, ?, ?)",
                    (ev.jid, pid, 1 if m.admin else 0),
                )
        return True

    def _ev_mensagem(self, ev: _EvMensagem) -> bool:
        if self._chat_excluido(ev.chat_jid):
            return False
        pessoa: _Pessoa | None = None
        if not ev.de_mim:
            pessoa = _contraparte(ev.chat_jid, ev.remetente) if not eh_grupo(ev.chat_jid) else ev.remetente
            if pessoa is not None and self._pessoa_excluida(pessoa):
                return False
        self._garantir_chat(ev.chat_jid)
        formas = _json(self._formas(ev.chat_jid))
        if self._uma(
            "SELECT 1 FROM mensagens WHERE msg_id = ?"
            " AND chat_jid IN (SELECT value FROM json_each(?)) LIMIT 1",
            (ev.msg_id, formas),
        ):
            return False
        pid = self._upsert_pessoa(pessoa) if pessoa is not None else None
        self._con.execute(
            "INSERT INTO mensagens(msg_id, chat_jid, pessoa_id, de_mim, ts, tipo, texto, citada_id, origem)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ev.msg_id,
                ev.chat_jid,
                pid,
                1 if ev.de_mim else 0,
                ev.ts,
                ev.tipo_msg,
                ev.texto,
                ev.citada_id,
                ev.origem,
            ),
        )
        return True

    def _achar_mensagem(self, chat_jid: str, msg_id: str) -> tuple[int, bool] | None:
        if self._chat_excluido(chat_jid):
            return None
        linha = self._uma(
            "SELECT id, apagada FROM mensagens WHERE msg_id = ?"
            " AND chat_jid IN (SELECT value FROM json_each(?))"
            " ORDER BY id LIMIT 1",
            (msg_id, _json(self._formas(chat_jid))),
        )
        return None if linha is None else (int(linha[0]), bool(linha[1]))

    def _ev_edicao(self, ev: _EvEdicao) -> bool:
        achada = self._achar_mensagem(ev.chat_jid, ev.msg_id)
        if achada is None or achada[1]:
            return False
        self._con.execute("UPDATE mensagens SET texto = ?, editada = 1 WHERE id = ?", (ev.texto, achada[0]))
        return True

    def _ev_apagada(self, ev: _EvApagada) -> bool:
        achada = self._achar_mensagem(ev.chat_jid, ev.msg_id)
        if achada is None or achada[1]:
            return False
        self._con.execute("UPDATE mensagens SET texto = '', apagada = 1 WHERE id = ?", (achada[0],))
        return True

    # ---- exclusões

    def exclusoes(self) -> dict[str, list[str]]:
        with self._lock:
            return {
                "jids": [r[0] for r in self._todas("SELECT jid FROM exclusoes ORDER BY jid")],
                "nomes": [
                    r[0] for r in self._todas("SELECT nome_normalizado FROM exclusoes_nome ORDER BY 1")
                ],
            }

    def adicionar_exclusao(self, jid: str) -> None:
        """Passa a barrar o JID (e a outra forma dele, se conhecida). Não apaga o que já existe."""
        canon = canonico(jid)
        with self._tx():
            formas = self._formas(canon)
            for f in formas:
                self._con.execute("INSERT OR IGNORE INTO exclusoes(jid) VALUES (?)", (f,))
            self._con.execute(
                "UPDATE chats SET excluido = 1 WHERE jid IN (SELECT value FROM json_each(?))",
                (_json(formas),),
            )

    # ---- política

    def resolver_conversas(
        self,
        conversas: list[str],
        grupos_com_privados: list[str],
        grupos_com_privados_por_nome: list[str],
    ) -> set[str]:
        """Conjunto de chat_jid canônicos permitidos (as duas formas dos privados, quando mapeadas)."""
        with self._lock:
            avisos: list[str] = []
            self.ultimos_avisos = avisos
            permitidos: set[str] = set()
            for bruto in conversas:
                try:
                    permitidos |= self._formas(canonico(bruto))
                except ValueError:
                    avisos.append(f"JID inválido na política (conversas): {bruto!r}")
            grupos: list[str] = []
            for bruto in grupos_com_privados:
                try:
                    jid = canonico(bruto)
                except ValueError:
                    avisos.append(f"JID inválido na política (grupos_com_privados): {bruto!r}")
                    continue
                if not eh_grupo(jid):
                    avisos.append(f"não é JID de grupo (grupos_com_privados): {bruto!r}")
                    continue
                grupos.append(jid)
            conhecidos = self._todas("SELECT jid, nome FROM chats WHERE grupo = 1 AND nome IS NOT NULL")
            for nome in grupos_com_privados_por_nome:
                alvo = normalizar_nome(nome)
                achados = [jid for jid, n in conhecidos if normalizar_nome(n) == alvo]
                if not achados:
                    avisos.append(f"nenhum grupo com o nome {nome!r}")
                elif len(achados) > 1:
                    avisos.append(f"nome de grupo ambíguo ({len(achados)} grupos), nada liberado: {nome!r}")
                else:
                    grupos.append(achados[0])
            excl = self._excl_jids()
            dono = self._ids_dono()
            for grupo in grupos:
                if grupo in excl:
                    continue
                permitidos.add(grupo)
                for pid, numero, lid in self._todas(
                    "SELECT p.id, p.numero, p.lid FROM membros m JOIN pessoas p ON p.id = m.pessoa"
                    " WHERE m.grupo_jid = ?",
                    (grupo,),
                ):
                    if pid in dono or (self._dono is not None and numero == self._dono):
                        continue
                    permitidos |= _jids_pessoa(numero, lid)
            return {j for j in permitidos if j not in excl and not (self._formas(j) & excl)}

    # ---- leitura

    def _nome_pessoa(self, pid: int | None, cache: dict[int | None, str | None]) -> str | None:
        if pid is None:
            return None
        if pid not in cache:
            linha = self._uma("SELECT nome_visto, numero, lid FROM pessoas WHERE id = ?", (pid,))
            cache[pid] = None if linha is None else (linha[0] or linha[1] or linha[2])
        return cache[pid]

    def _nome_conversa(self, formas: set[str], display: str) -> str:
        linha = self._uma(
            "SELECT nome FROM chats WHERE jid IN (SELECT value FROM json_each(?))"
            " AND nome IS NOT NULL LIMIT 1",
            (_json(formas),),
        )
        if linha:
            return str(linha[0])
        if not eh_grupo(display):
            for jid in formas:
                p = self._uma(
                    "SELECT nome_visto FROM pessoas WHERE (numero IS NOT NULL AND numero = ?)"
                    " OR (lid IS NOT NULL AND lid = ?)",
                    (numero_de(jid), jid if eh_lid(jid) else None),
                )
                if p and p[0]:
                    return str(p[0])
        return display

    def conversas(self, permitidos: set[str] | None) -> list[dict[str, Any]]:
        """Conversas (privados em número e LID unificados). ``None`` = todas (uso da CLI)."""
        with self._lock:
            efet = None if permitidos is None else self._efetivos(permitidos)
            stats = {
                r[0]: (int(r[1]), r[2])
                for r in self._todas(
                    "SELECT chat_jid, count(*), max(ts) FROM mensagens WHERE apagada = 0 GROUP BY chat_jid"
                )
            }
            grupos: set[tuple[str, ...]] = set()
            for (jid,) in self._todas("SELECT jid FROM chats"):
                if efet is None or jid in efet:
                    grupos.add(tuple(sorted(self._formas(jid))))
            saida: list[dict[str, Any]] = []
            for chave in grupos:
                formas = set(chave) if efet is None else set(chave) & efet
                display = _preferida(formas)
                total = sum(stats.get(f, (0, None))[0] for f in formas)
                tss = [stats[f][1] for f in formas if f in stats and stats[f][1] is not None]
                saida.append(
                    {
                        "chat": display,
                        "nome": self._nome_conversa(formas, display),
                        "grupo": eh_grupo(display),
                        "ultima_ts": max(tss) if tss else None,
                        "total_msgs": total,
                    }
                )
            saida.sort(key=lambda c: (c["ultima_ts"] is None, -(c["ultima_ts"] or 0), c["chat"]))
            return saida

    def _alvo(self, chat: str | None, permitidos: set[str]) -> tuple[set[str], set[str]]:
        """(efetivos, alvo): conjuntos de chat_jid onde se pode ler. Vazio se chat fora de permitidos."""
        efetivos = self._efetivos(permitidos)
        if chat is None:
            return efetivos, efetivos
        return efetivos, self._formas(canonico(chat)) & efetivos

    def buscar(
        self,
        q: str,
        permitidos: set[str],
        chat: str | None = None,
        desde: int | None = None,
        ate: int | None = None,
        limite: int = 20,
    ) -> list[dict[str, Any]]:
        if not 1 <= limite <= LIMITE_BUSCA_MAX:
            raise ValueError(f"limite deve estar entre 1 e {LIMITE_BUSCA_MAX}")
        match = fts_literal(q)
        with self._lock:
            efetivos, alvo = self._alvo(chat, permitidos)
            if not match or not alvo:
                return []
            linhas = self._todas(
                "SELECT m.msg_id, m.chat_jid, m.ts, m.de_mim, m.pessoa_id,"
                " snippet(mensagens_fts, 0, '', '', '…', 16)"
                " FROM mensagens_fts JOIN mensagens m ON m.rowid = mensagens_fts.rowid"
                " WHERE mensagens_fts MATCH ? AND m.apagada = 0"
                " AND m.chat_jid IN (SELECT value FROM json_each(?))"
                " AND (? IS NULL OR m.ts >= ?) AND (? IS NULL OR m.ts <= ?)"
                " ORDER BY mensagens_fts.rank, m.ts DESC, m.id DESC LIMIT ?",
                (match, _json(alvo), desde, desde, ate, ate, limite),
            )
            pessoas: dict[int | None, str | None] = {}
            exibicao: dict[str, tuple[str, str]] = {}
            itens: list[dict[str, Any]] = []
            for msg_id, chat_jid, ts, de_mim, pid, trecho in linhas:
                if chat_jid not in exibicao:
                    formas = self._formas(chat_jid) & efetivos
                    display = _preferida(formas)
                    exibicao[chat_jid] = (display, self._nome_conversa(formas, display))
                display, nome = exibicao[chat_jid]
                itens.append(
                    {
                        "msg_id": msg_id,
                        "chat": display,
                        "chat_nome": nome,
                        "remetente": self._nome_pessoa(pid, pessoas),
                        "de_mim": bool(de_mim),
                        "ts": ts,
                        "trecho": trecho,
                    }
                )
            return itens

    def thread(
        self, chat: str, permitidos: set[str], ate: int | None = None, limite: int = 50
    ) -> list[dict[str, Any]]:
        """Últimas ``limite`` mensagens (até ``ate``), em ordem cronológica."""
        if not 1 <= limite <= LIMITE_THREAD_MAX:
            raise ValueError(f"limite deve estar entre 1 e {LIMITE_THREAD_MAX}")
        with self._lock:
            efetivos, alvo = self._alvo(chat, permitidos)
            if not alvo:
                return []
            linhas = self._todas(
                "SELECT m.msg_id, m.chat_jid, m.ts, m.de_mim, m.pessoa_id, m.tipo, m.texto,"
                " m.citada_id, m.editada"
                " FROM mensagens m WHERE m.chat_jid IN (SELECT value FROM json_each(?)) AND m.apagada = 0"
                " AND (? IS NULL OR m.ts <= ?) ORDER BY m.ts DESC, m.id DESC LIMIT ?",
                (_json(alvo), ate, ate, limite),
            )
            pessoas: dict[int | None, str | None] = {}
            formas = self._formas(canonico(chat)) & efetivos
            display = _preferida(formas)
            nome = self._nome_conversa(formas, display)
            itens = [
                {
                    "msg_id": msg_id,
                    "chat": display,
                    "chat_nome": nome,
                    "remetente": self._nome_pessoa(pid, pessoas),
                    "de_mim": bool(de_mim),
                    "ts": ts,
                    "tipo": tipo,
                    "texto": texto,
                    "citada_id": citada,
                    "editada": bool(editada),
                }
                for msg_id, _chat, ts, de_mim, pid, tipo, texto, citada, editada in linhas
            ]
            itens.reverse()
            return itens

    # ---- esquecer

    def _purgar(self, jids: set[str]) -> dict[str, int]:
        """Apaga mensagens (FTS pelos triggers), membros e chats dos JIDs dados."""
        arg = _json(jids)
        msgs = self._con.execute(
            "DELETE FROM mensagens WHERE chat_jid IN (SELECT value FROM json_each(?))", (arg,)
        ).rowcount
        membros = self._con.execute(
            "DELETE FROM membros WHERE grupo_jid IN (SELECT value FROM json_each(?))", (arg,)
        ).rowcount
        chats = self._con.execute(
            "DELETE FROM chats WHERE jid IN (SELECT value FROM json_each(?))", (arg,)
        ).rowcount
        return {"mensagens": msgs, "conversas": chats, "membros": membros, "pessoas": 0}

    def esquecer_conversa(self, jid: str) -> dict[str, int]:
        """Apaga a conversa (as duas formas, se privada) e a põe na exclusão."""
        canon = canonico(jid)
        with self._tx():
            formas = self._formas(canon)
            contagens = self._purgar(formas)
            for f in formas:
                self._con.execute("INSERT OR IGNORE INTO exclusoes(jid) VALUES (?)", (f,))
            return contagens

    def esquecer_pessoa(self, numero_ou_lid: str) -> dict[str, int]:
        """Apaga mensagens da pessoa, as conversas privadas dela, o registro, e a põe na exclusão."""
        texto = numero_ou_lid.strip()
        numero: str | None
        lid: str | None
        if "@" in texto:
            canon = canonico(texto)
            if eh_grupo(canon):
                raise ValueError("JID de grupo não é pessoa; use esquecer_conversa")
            numero, lid = numero_de(canon), (canon if eh_lid(canon) else None)
            candidatos_lid = lid
        else:
            digitos = texto.lstrip("+")
            if not (digitos.isascii() and digitos.isdigit()):
                raise ValueError("número inválido: informe dígitos ou um JID/LID")
            numero, lid = digitos, None
            candidatos_lid = f"{digitos}@lid"  # dígitos soltos também podem ser um LID
        with self._tx():
            linhas = self._todas(
                "SELECT id, numero, lid FROM pessoas WHERE (numero IS NOT NULL AND numero = ?)"
                " OR (lid IS NOT NULL AND lid = ?)",
                (numero, candidatos_lid),
            )
            ids = [int(r[0]) for r in linhas]
            formas = _jids_pessoa(numero, lid)
            for _id, n, li in linhas:
                formas |= _jids_pessoa(n, li)
            arg_ids, arg_formas = _json(ids), _json(formas)
            msgs = self._con.execute(
                "DELETE FROM mensagens WHERE pessoa_id IN (SELECT value FROM json_each(?))"
                " OR chat_jid IN (SELECT value FROM json_each(?))",
                (arg_ids, arg_formas),
            ).rowcount
            membros = self._con.execute(
                "DELETE FROM membros WHERE pessoa IN (SELECT value FROM json_each(?))", (arg_ids,)
            ).rowcount
            chats = self._con.execute(
                "DELETE FROM chats WHERE jid IN (SELECT value FROM json_each(?))", (arg_formas,)
            ).rowcount
            pessoas = self._con.execute(
                "DELETE FROM pessoas WHERE id IN (SELECT value FROM json_each(?))", (arg_ids,)
            ).rowcount
            for f in formas:
                self._con.execute("INSERT OR IGNORE INTO exclusoes(jid) VALUES (?)", (f,))
            return {"mensagens": msgs, "conversas": chats, "membros": membros, "pessoas": pessoas}
