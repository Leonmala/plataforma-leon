from __future__ import annotations

import json
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from plataforma_broker.auditoria import Auditoria

JID = "5511999990001@s.whatsapp.net"
Q_SECRETO = "senha do cofre 1234"


class Relogio:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def relogio() -> Relogio:
    return Relogio()


@pytest.fixture
def aud(tmp_path: Path, relogio: Relogio) -> Auditoria:
    return Auditoria(tmp_path, relogio=relogio)


def _linhas(tmp_path: Path, mes: str = "2026-12") -> list[str]:
    return (tmp_path / "audit" / f"{mes}.jsonl").read_text(encoding="utf-8").splitlines()


def _encher(aud: Auditoria, n: int = 5) -> None:
    for i in range(n):
        aud.registrar(
            "mkt", "wa_search", "permitido" if i % 2 == 0 else "negado", "ok", [JID], {"q": Q_SECRETO, "i": i}
        )


def test_campos_e_cadeia(tmp_path: Path, aud: Auditoria) -> None:
    _encher(aud, 3)
    regs = [json.loads(linha) for linha in _linhas(tmp_path)]
    assert [r["seq"] for r in regs] == [1, 2, 3]
    assert list(regs[0]) == [
        "seq",
        "ts",
        "agente",
        "ferramenta",
        "decisao",
        "motivo",
        "recursos",
        "args_hash",
        "hash_anterior",
        "hash",
    ]
    assert regs[0]["hash_anterior"] == "0" * 64
    assert regs[1]["hash_anterior"] == regs[0]["hash"]
    assert regs[2]["hash_anterior"] == regs[1]["hash"]
    assert regs[0]["ts"].startswith("2026-12-28T12:00:00")


def test_nunca_grava_jid_nem_q_em_claro(tmp_path: Path, aud: Auditoria) -> None:
    _encher(aud, 2)
    bruto = (tmp_path / "audit" / "2026-12.jsonl").read_text(encoding="utf-8")
    assert JID not in bruto and "5511999990001" not in bruto
    assert Q_SECRETO not in bruto and "cofre" not in bruto
    reg = json.loads(bruto.splitlines()[0])
    assert reg["recursos"] == [aud.pseudonimo(JID)]
    assert reg["args_hash"] != ""
    # pseudônimo é determinístico e depende da chave
    assert aud.pseudonimo(JID) == aud.pseudonimo(JID)
    assert aud.pseudonimo(JID) != aud.pseudonimo(JID + "x")


def test_chave_e_arquivos_com_modo_restrito(tmp_path: Path, aud: Auditoria) -> None:
    _encher(aud, 1)
    assert stat.S_IMODE((tmp_path / "chave-hmac").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "audit" / "2026-12.jsonl").stat().st_mode) == 0o600


def test_verify_ok(aud: Auditoria) -> None:
    _encher(aud, 6)
    r = aud.verify()
    assert r.ok and r.registros == 6 and r.seq is None


def test_verify_sem_registros_ok(aud: Auditoria) -> None:
    assert aud.verify().ok


def test_adulterado_campo_aponta_o_registro(tmp_path: Path, aud: Auditoria) -> None:
    _encher(aud, 6)
    arq = tmp_path / "audit" / "2026-12.jsonl"
    linhas = arq.read_text(encoding="utf-8").splitlines()
    reg = json.loads(linhas[3])
    reg["decisao"] = "permitido" if reg["decisao"] == "negado" else "negado"
    linhas[3] = json.dumps(reg)
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    r = aud.verify()
    assert not r.ok
    assert r.seq == 4 and r.linha == 4 and r.arquivo == "2026-12.jsonl"


def test_adulterado_refazendo_hash_sem_a_chave_e_detectado(tmp_path: Path, aud: Auditoria) -> None:
    import hashlib

    _encher(aud, 4)
    arq = tmp_path / "audit" / "2026-12.jsonl"
    linhas = arq.read_text(encoding="utf-8").splitlines()
    reg = json.loads(linhas[1])
    reg["motivo"] = "forjado"
    sem = {k: v for k, v in reg.items() if k != "hash"}
    canon = json.dumps(sem, sort_keys=True, separators=(",", ":"))
    reg["hash"] = hashlib.sha256(canon.encode()).hexdigest()  # atacante sem a chave
    linhas[1] = json.dumps(reg)
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    r = aud.verify()
    assert not r.ok and r.seq == 2


def test_registro_removido_do_meio(tmp_path: Path, aud: Auditoria) -> None:
    _encher(aud, 5)
    arq = tmp_path / "audit" / "2026-12.jsonl"
    linhas = arq.read_text(encoding="utf-8").splitlines()
    del linhas[2]
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    r = aud.verify()
    assert not r.ok and r.seq == 4  # o 1º registro que não bate é o seguinte ao removido


def test_linhas_trocadas_de_ordem(tmp_path: Path, aud: Auditoria) -> None:
    _encher(aud, 4)
    arq = tmp_path / "audit" / "2026-12.jsonl"
    linhas = arq.read_text(encoding="utf-8").splitlines()
    linhas[1], linhas[2] = linhas[2], linhas[1]
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    r = aud.verify()
    assert not r.ok and r.seq == 3


def test_linha_lixo_e_linha_vazia(tmp_path: Path, aud: Auditoria) -> None:
    _encher(aud, 3)
    arq = tmp_path / "audit" / "2026-12.jsonl"
    linhas = arq.read_text(encoding="utf-8").splitlines()
    arq.write_text("\n".join([*linhas[:2], "isto não é json"]) + "\n", encoding="utf-8")
    r = aud.verify()
    assert not r.ok and r.linha == 3


def test_cadeia_continua_apos_reabrir_e_na_virada_do_mes(tmp_path: Path, relogio: Relogio) -> None:
    a1 = Auditoria(tmp_path, relogio=relogio)
    _encher(a1, 2)
    relogio.t = datetime(2027, 1, 2, 9, 0, 0, tzinfo=UTC)
    a2 = Auditoria(tmp_path, relogio=relogio)  # nova instância (ex.: CLI) continua a cadeia
    _encher(a2, 2)
    assert (tmp_path / "audit" / "2027-01.jsonl").exists()
    r = a2.verify()
    assert r.ok and r.registros == 4
    primeiro_jan = json.loads(_linhas(tmp_path, "2027-01")[0])
    ultimo_dez = json.loads(_linhas(tmp_path)[-1])
    assert primeiro_jan["seq"] == 3
    assert primeiro_jan["hash_anterior"] == ultimo_dez["hash"]


def test_adulterar_arquivo_de_mes_anterior(tmp_path: Path, relogio: Relogio) -> None:
    aud = Auditoria(tmp_path, relogio=relogio)
    _encher(aud, 2)
    relogio.t = datetime(2027, 1, 2, tzinfo=UTC)
    _encher(aud, 2)
    arq = tmp_path / "audit" / "2026-12.jsonl"
    linhas = arq.read_text(encoding="utf-8").splitlines()
    reg = json.loads(linhas[0])
    reg["agente"] = "outro"
    linhas[0] = json.dumps(reg)
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    r = aud.verify()
    assert not r.ok and r.arquivo == "2026-12.jsonl" and r.seq == 1


def test_registro_movido_para_outro_mes_e_detectado(tmp_path: Path, relogio: Relogio) -> None:
    aud = Auditoria(tmp_path, relogio=relogio)
    _encher(aud, 2)
    (tmp_path / "audit" / "2026-12.jsonl").rename(tmp_path / "audit" / "2026-11.jsonl")
    assert not aud.verify().ok


@pytest.mark.parametrize(
    ("campo", "valor"),
    [("agente", "a b"), ("ferramenta", ""), ("motivo", "x" * 200), ("decisao", "talvez")],
)
def test_valores_invalidos_nao_entram(aud: Auditoria, campo: str, valor: str) -> None:
    args = {"agente": "a", "ferramenta": "f", "decisao": "permitido", "motivo": "ok"}
    args[campo] = valor
    with pytest.raises(ValueError):
        aud.registrar(args["agente"], args["ferramenta"], args["decisao"], args["motivo"])


def test_chave_corrompida_falha(tmp_path: Path) -> None:
    (tmp_path / "chave-hmac").write_text("curta")
    with pytest.raises(ValueError):
        Auditoria(tmp_path)
