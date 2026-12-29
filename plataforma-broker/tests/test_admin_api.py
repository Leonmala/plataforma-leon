"""Endpoint admin `POST /admin/aplicar`: autenticação, validação total, gravação, recarga viva e tokens."""

from __future__ import annotations

import asyncio
import json
import logging
import stat
from collections.abc import Coroutine, MutableMapping
from pathlib import Path
from typing import Any

import pytest

from plataforma_broker import admin_api
from plataforma_broker.admin_api import AplicadorDePoliticas, criar_app_admin
from plataforma_broker.politica import PoliticasVigentes, carregar_politicas
from tests.asgi import chamar
from tests.conftest import Infra

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
CANARIO = "CANARIO-ADMIN-8c2f"

LEITURA = "ferramentas: [vault_listar, vault_ler]\nvault:\n  limite_mb: 10\n"


def yaml_de(agente: str, corpo: str = LEITURA) -> str:
    return f"agente: {agente}\n{corpo}"


def rodar[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class Mundo:
    def __init__(self, infra: Infra) -> None:
        self.infra = infra
        self.vigentes = PoliticasVigentes()
        self.aplicador = AplicadorDePoliticas(infra.dados, self.vigentes, infra.tokens, infra.auditoria)
        self.app = criar_app_admin(self.aplicador, infra.auditoria, TOKEN)
        self.pasta = infra.dados / "politicas"

    def post(
        self, politicas: object, headers: dict[str, str] | None = None, bruto: bytes | None = None
    ) -> tuple[int, Any]:
        corpo = bruto if bruto is not None else json.dumps({"politicas": politicas}).encode()
        status, _, dados = rodar(
            chamar(
                self.app, "POST", "/admin/aplicar", headers=AUTH if headers is None else headers, corpo=corpo
            )
        )
        return status, json.loads(dados) if dados else None

    def em_disco(self) -> dict[str, str]:
        if not self.pasta.is_dir():
            return {}
        return {p.name: p.read_text() for p in sorted(self.pasta.iterdir())}

    def audit_bruto(self) -> str:
        return "".join(a.read_text() for a in sorted((self.infra.dados / "audit").glob("*.jsonl")))


@pytest.fixture
def m(infra: Infra) -> Mundo:
    return Mundo(infra)


# --- autenticação ---------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "cabecalho",
    [
        {},
        {"Authorization": "Bearer errado"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": "Bearer "},
    ],
)
def test_sem_token_ou_token_errado_da_401_e_nada_muda(m: Mundo, cabecalho: dict[str, str]) -> None:
    status, _ = m.post({"a": yaml_de("a")}, headers=cabecalho)
    assert status == 401
    assert m.em_disco() == {} and len(m.vigentes) == 0


def test_token_de_agente_e_de_ingest_nao_abrem_o_admin(m: Mundo) -> None:
    for tipo in ("agente", "ingest"):
        token = m.infra.tokens.emitir("a", tipo=tipo)
        status, _ = m.post({"a": yaml_de("a")}, headers={"Authorization": f"Bearer {token}"})
        assert status == 401
    assert m.em_disco() == {}


def test_rota_ou_metodo_fora_da_lista_da_403_com_token_certo(m: Mundo) -> None:
    for metodo, caminho in [
        ("GET", "/admin/aplicar"),
        ("PUT", "/admin/aplicar"),
        ("DELETE", "/admin/aplicar"),
        ("POST", "/admin/outra"),
        ("POST", "/admin/aplicar/"),
        ("GET", "/"),
        ("POST", "/mcp"),
        ("POST", "/interno/aprovar"),
    ]:
        status, _, _ = rodar(chamar(m.app, metodo, caminho, headers=AUTH, corpo=b"{}"))
        assert status == 403, (metodo, caminho)


def test_rota_sem_token_da_401_e_nao_403(m: Mundo) -> None:
    status, _, _ = rodar(chamar(m.app, "GET", "/qualquer", headers={}))
    assert status == 401  # quem não se autentica nem descobre quais rotas existem


def test_negacoes_vao_para_a_auditoria_sem_o_token(m: Mundo) -> None:
    m.post({}, headers={"Authorization": "Bearer segredo-apresentado-123"})
    bruto = m.audit_bruto()
    assert "token_invalido" in bruto and "segredo-apresentado-123" not in bruto and TOKEN not in bruto


def test_token_admin_curto_demais_nao_cria_o_app(infra: Infra, m: Mundo) -> None:
    with pytest.raises(ValueError, match="token admin"):
        criar_app_admin(m.aplicador, infra.auditoria, "curto")


def test_conexao_nao_http_e_fechada(m: Mundo) -> None:
    enviados: list[dict[str, Any]] = []

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "websocket.connect"}

    async def send(msg: MutableMapping[str, Any]) -> None:
        enviados.append(dict(msg))

    rodar(m.app({"type": "websocket", "headers": [], "path": "/admin/aplicar"}, receive, send))
    assert enviados == [{"type": "websocket.close", "code": 1008}]


# --- aplicação feliz ------------------------------------------------------------------------------------
def test_aplicar_grava_recarrega_e_emite_token_para_quem_nao_tem(m: Mundo) -> None:
    status, corpo = m.post({"b": yaml_de("b"), "a": yaml_de("a")})
    assert status == 200
    assert corpo["aplicadas"] == ["a", "b"]  # ordenado
    assert sorted(corpo["tokens_novos"]) == ["a", "b"]
    assert m.em_disco() == {"a.yaml": yaml_de("a"), "b.yaml": yaml_de("b")}
    assert sorted(m.vigentes) == ["a", "b"] and m.vigentes["a"].vault_limite_mb == 10
    for agente, token in corpo["tokens_novos"].items():
        assert m.infra.tokens.validar(token) == (agente, "agente")


def test_resposta_nao_pode_ir_para_cache(m: Mundo) -> None:
    _, cab, _ = rodar(
        chamar(m.app, "POST", "/admin/aplicar", headers=AUTH, corpo=json.dumps({"politicas": {}}).encode())
    )
    assert cab["cache-control"] == "no-store"


def test_arquivos_sem_permissao_de_escrita_para_outros_e_sem_sobras(m: Mundo) -> None:
    m.post({"a": yaml_de("a")})
    m.post({"a": yaml_de("a", "ferramentas: [vault_ler]\nvault:\n  limite_mb: 20\n")})
    arq = m.pasta / "a.yaml"
    assert stat.S_IMODE(arq.stat().st_mode) & 0o027 == 0  # sem escrita para o grupo e nada para outros
    assert sorted(p.name for p in m.pasta.iterdir()) == ["a.yaml"]  # nada de .tmp
    assert not list(m.infra.dados.glob(".politicas-validacao-*"))


def test_reaplicar_o_mesmo_conjunto_nao_emite_token_de_novo(m: Mundo) -> None:
    _, primeiro = m.post({"a": yaml_de("a")})
    status, segundo = m.post({"a": yaml_de("a")})
    assert status == 200 and segundo == {"aplicadas": ["a"], "tokens_novos": {}}
    assert m.infra.tokens.validar(primeiro["tokens_novos"]["a"]) == ("a", "agente")


def test_mudar_a_politica_recarrega_sem_novo_token(m: Mundo) -> None:
    m.post({"a": yaml_de("a")})
    novo = yaml_de("a", "ferramentas: [vault_ler]\nvault:\n  limite_mb: 77\n")
    status, corpo = m.post({"a": novo})
    assert status == 200 and corpo["tokens_novos"] == {}
    assert m.vigentes["a"].vault_limite_mb == 77 and m.vigentes["a"].ferramentas == ("vault_ler",)
    assert (m.pasta / "a.yaml").read_text() == novo


def test_agente_ausente_do_conjunto_some_do_disco_e_da_memoria(m: Mundo) -> None:
    m.post({"a": yaml_de("a"), "b": yaml_de("b")})
    status, corpo = m.post({"a": yaml_de("a")})
    assert status == 200 and corpo["aplicadas"] == ["a"]
    assert sorted(p.name for p in m.pasta.iterdir()) == ["a.yaml"]
    assert "b" not in m.vigentes and "a" in m.vigentes


def test_conjunto_vazio_remove_todas(m: Mundo) -> None:
    m.post({"a": yaml_de("a")})
    status, corpo = m.post({})
    assert status == 200 and corpo == {"aplicadas": [], "tokens_novos": {}}
    assert m.em_disco() == {} and len(m.vigentes) == 0


def test_token_revogado_ganha_novo_na_proxima_aplicacao(m: Mundo) -> None:
    _, c1 = m.post({"a": yaml_de("a")})
    m.infra.tokens.revogar("a")
    _, c2 = m.post({"a": yaml_de("a")})
    assert list(c2["tokens_novos"]) == ["a"] and c2["tokens_novos"]["a"] != c1["tokens_novos"]["a"]
    assert m.infra.tokens.validar(c1["tokens_novos"]["a"]) is None


def test_token_expirado_ganha_novo(m: Mundo) -> None:
    _, c1 = m.post({"a": yaml_de("a")})
    m.infra.relogio.agora += 91 * 86400
    _, c2 = m.post({"a": yaml_de("a")})
    assert list(c2["tokens_novos"]) == ["a"] and c1["tokens_novos"]["a"] != c2["tokens_novos"]["a"]


def test_so_agentes_sem_token_recebem(m: Mundo) -> None:
    antigo = m.infra.tokens.emitir("a")
    _, corpo = m.post({"a": yaml_de("a"), "b": yaml_de("b")})
    assert list(corpo["tokens_novos"]) == ["b"]
    assert m.infra.tokens.validar(antigo) == ("a", "agente")  # o token do A continua o mesmo


def test_token_de_ingest_nao_conta_como_token_do_agente(m: Mundo) -> None:
    m.infra.tokens.emitir("a", tipo="ingest")
    _, corpo = m.post({"a": yaml_de("a")})
    assert list(corpo["tokens_novos"]) == ["a"]


def test_conjunto_aplicado_e_o_que_o_broker_le_na_partida(m: Mundo) -> None:
    m.post({"a": yaml_de("a"), "b": yaml_de("b", "ferramentas: [wa_conversas]\n")})
    relido = carregar_politicas(m.pasta)
    assert relido == dict(m.vigentes) and relido["a"].hash == m.vigentes["a"].hash


def test_politica_antiga_do_disco_que_nao_esta_no_conjunto_e_removida_mesmo_se_invalida(m: Mundo) -> None:
    m.pasta.mkdir()
    (m.pasta / "velha.yaml").write_text("isto nao e politica: [")
    status, _ = m.post({"a": yaml_de("a")})
    assert status == 200 and sorted(p.name for p in m.pasta.iterdir()) == ["a.yaml"]


# --- rejeição total -------------------------------------------------------------------------------------
def test_uma_invalida_derruba_o_lote_com_codigos_e_nada_muda(m: Mundo) -> None:
    m.post({"a": yaml_de("a")})
    antes_disco, antes_vig = m.em_disco(), dict(m.vigentes)
    ruim = f"agente: c\nferramentas: [{CANARIO}]\n"
    status, corpo = m.post(
        {
            "a": yaml_de("a", "ferramentas: [vault_ler]\nvault:\n  limite_mb: 99\n"),
            "b": yaml_de("b"),
            "c": ruim,
            "d": yaml_de("d", "ferramentas: [vault_ler]\nvault:\n  limite_mb: 0\n"),
        }
    )
    assert status == 400
    assert corpo == {
        "erro": "politicas_invalidas",
        "invalidas": [
            {"agente": "c", "codigo": "ferramenta_desconhecida"},
            {"agente": "d", "codigo": "vault_limite_invalido"},
        ],
    }
    assert m.em_disco() == antes_disco and dict(m.vigentes) == antes_vig
    assert m.infra.tokens.tem_token_ativo("a") and not m.infra.tokens.tem_token_ativo(
        "b"
    )  # B nem ganhou token


def test_resposta_audit_e_log_nunca_ecoam_o_yaml(m: Mundo, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    ruim = f"agente: c\nferramentas: [vault_ler]\nchave_secreta_{CANARIO}: 1\nvault:\n  limite_mb: 1\n"
    status, _, bruto = rodar(
        chamar(
            m.app,
            "POST",
            "/admin/aplicar",
            headers=AUTH,
            corpo=json.dumps({"politicas": {"c": ruim}}).encode(),
        )
    )
    assert status == 400
    assert CANARIO not in bruto.decode() and CANARIO not in m.audit_bruto() and CANARIO not in caplog.text
    assert json.loads(bruto)["invalidas"] == [{"agente": "c", "codigo": "chave_desconhecida"}]


@pytest.mark.parametrize(
    ("yaml_texto", "codigo"),
    [
        ("agente: [", "yaml_invalido"),
        ("agente: a\nagente: a\nferramentas: []\n", "yaml_invalido"),  # chave duplicada
        ("agente: b\nferramentas: []\n", "agente_diverge_do_nome"),
        ("ferramentas: []\n", "agente_invalido"),
        ("agente: a\nferramentas: [terminal]\n", "ferramenta_desconhecida"),
        ("agente: a\nferramentas: [vault_ler]\n", "vault_ausente"),
        ("agente: a\nferramentas: [vault_escrever]\nvault:\n  limite_mb: 5\n", "escrita_exigida"),
        ("agente: a\nferramentas: []\nvault:\n  limite_mb: 201\n", "vault_limite_invalido"),
        ("agente: a\nferramentas: []\nextra: 1\n", "chave_desconhecida"),
        ("agente: a\nferramentas: [wa_enviar]\n", "escrita_exigida"),
    ],
)
def test_codigos_por_tipo_de_erro(m: Mundo, yaml_texto: str, codigo: str) -> None:
    status, corpo = m.post({"a": yaml_texto})
    assert status == 400 and corpo["invalidas"] == [{"agente": "a", "codigo": codigo}]
    assert m.em_disco() == {}


@pytest.mark.parametrize("nome", ["A", "../a", "a/b", "", "a b", ".", "a.yaml", "x" * 65, "-a"])
def test_nome_de_agente_invalido(m: Mundo, tmp_path: Path, nome: str) -> None:
    status, corpo = m.post({nome: yaml_de("a")})
    assert status == 400 and corpo["invalidas"] == [{"agente": None, "codigo": "nome_invalido"}]
    assert m.em_disco() == {} and not (tmp_path.parent / "a.yaml").exists()


@pytest.mark.parametrize("valor", [None, 5, ["a"], {"agente": "a"}, True])
def test_yaml_que_nao_e_texto(m: Mundo, valor: object) -> None:
    status, corpo = m.post({"a": valor})
    assert status == 400 and corpo["invalidas"] == [{"agente": "a", "codigo": "yaml_nao_texto"}]


def test_yaml_grande_demais(m: Mundo) -> None:
    status, corpo = m.post({"a": yaml_de("a") + "# " + "x" * 70_000 + "\n"})
    assert status == 400 and corpo["invalidas"] == [{"agente": "a", "codigo": "yaml_grande_demais"}]


def test_texto_com_substituto_isolado_nao_e_utf8(m: Mundo) -> None:
    status, corpo = m.post({"a": "agente: a\nferramentas: []\n# \ud800\n"})
    assert status == 400 and corpo["invalidas"] == [{"agente": "a", "codigo": "yaml_invalido"}]


def test_muitas_politicas(m: Mundo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_api, "MAX_POLITICAS", 2)
    status, corpo = m.post({n: yaml_de(n) for n in ("a", "b", "c")})
    assert status == 400 and corpo["invalidas"] == [{"agente": None, "codigo": "politicas_demais"}]


@pytest.mark.parametrize(
    "bruto",
    [
        b"{nao e json",
        b"",
        b"[]",
        b'"texto"',
        b"null",
        b"{}",
        b'{"politicas": []}',
        b'{"politicas": "a"}',
        b'{"politicas": null}',
        b'{"politicas": {}, "extra": 1}',
        b"[" * 100_000,
    ],
)
def test_corpo_malformado_da_400_e_nada_muda(m: Mundo, bruto: bytes) -> None:
    m.post({"a": yaml_de("a")})
    status, corpo = m.post(None, bruto=bruto)
    assert status == 400 and corpo["erro"] in {"json_invalido", "corpo_invalido"}
    assert sorted(m.vigentes) == ["a"]


def test_corpo_gigante_da_413_antes_de_processar(m: Mundo) -> None:
    status, _, _ = rodar(
        chamar(m.app, "POST", "/admin/aplicar", headers=AUTH, corpo=b"x" * (2 * 1024 * 1024))
    )
    assert status == 413
    pedacos = (b"x" * 600_000, b"x" * 600_000)  # sem content-length: o limite vale na leitura
    status, _, _ = rodar(
        chamar(m.app, "POST", "/admin/aplicar", headers=AUTH, corpo=pedacos, content_length=False)
    )
    assert status == 413 and m.em_disco() == {}


# --- falha na gravação ------------------------------------------------------------------------------------
def test_falha_no_meio_da_gravacao_reverte_disco_e_memoria(m: Mundo, monkeypatch: pytest.MonkeyPatch) -> None:
    m.post({"a": yaml_de("a"), "b": yaml_de("b")})
    antes_disco, antes_vig = m.em_disco(), dict(m.vigentes)
    original = AplicadorDePoliticas._escrever_atomico
    chamadas: list[str] = []

    def falha_na_segunda(caminho: Path, bruto: bytes) -> None:
        chamadas.append(caminho.name)
        if len(chamadas) == 2:
            raise OSError("disco cheio")
        original(caminho, bruto)

    monkeypatch.setattr(AplicadorDePoliticas, "_escrever_atomico", staticmethod(falha_na_segunda))
    novo_a = yaml_de("a", "ferramentas: [vault_ler]\nvault:\n  limite_mb: 11\n")
    novo_b = yaml_de("b", "ferramentas: [vault_ler]\nvault:\n  limite_mb: 12\n")
    status, corpo = m.post({"a": novo_a, "b": novo_b, "c": yaml_de("c")})
    assert status == 500 and corpo == {"erro": "erro_gravacao"}
    monkeypatch.undo()
    assert m.em_disco() == antes_disco and dict(m.vigentes) == antes_vig
    assert not m.infra.tokens.tem_token_ativo("c")


def test_falha_na_remocao_reverte_tambem_o_que_ja_foi_gravado(
    m: Mundo, monkeypatch: pytest.MonkeyPatch
) -> None:
    m.post({"a": yaml_de("a"), "b": yaml_de("b")})
    antes_disco = m.em_disco()
    original = Path.unlink

    def falha_ao_remover_b(self: Path, missing_ok: bool = False) -> None:
        if self.name == "b.yaml":
            raise OSError("somente leitura")
        original(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", falha_ao_remover_b)
    novo_a = yaml_de("a", "ferramentas: [vault_ler]\nvault:\n  limite_mb: 11\n")
    status, corpo = m.post({"a": novo_a})
    assert status == 500 and corpo == {"erro": "erro_gravacao"}
    monkeypatch.undo()
    assert m.em_disco() == antes_disco and sorted(m.vigentes) == ["a", "b"]
    assert m.vigentes["a"].vault_limite_mb == 10


def test_falha_ao_emitir_token_nao_deixa_token_orfao(m: Mundo, monkeypatch: pytest.MonkeyPatch) -> None:
    original = m.infra.tokens.emitir
    emitidos: list[str] = []

    def emitir(agente: str, tipo: str = "agente") -> str:
        if emitidos:
            raise RuntimeError("banco travado")
        emitidos.append(agente)
        return original(agente, tipo)

    monkeypatch.setattr(m.infra.tokens, "emitir", emitir)
    status, corpo = m.post({"a": yaml_de("a"), "b": yaml_de("b")})
    assert status == 500 and corpo == {"erro": "erro_tokens"}
    assert not m.infra.tokens.tem_token_ativo("a")  # o que foi emitido foi revogado: ninguém recebeu


def test_rollback_de_token_nao_mexe_nos_outros_tokens_do_agente(
    m: Mundo, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest = m.infra.tokens.emitir("a", tipo="ingest")
    original = m.infra.tokens.emitir
    n = 0

    def emitir(agente: str, tipo: str = "agente") -> str:
        nonlocal n
        n += 1
        if n == 2:
            raise RuntimeError("banco travado")
        return original(agente, tipo)

    monkeypatch.setattr(m.infra.tokens, "emitir", emitir)
    status, _ = m.post({"a": yaml_de("a"), "b": yaml_de("b")})
    assert status == 500
    assert m.infra.tokens.validar(ingest) == ("a", "ingest") and not m.infra.tokens.tem_token_ativo("a")


# --- auditoria ----------------------------------------------------------------------------------------------
def test_auditoria_registra_hashes_e_nomes_sem_tokens_nem_yaml(m: Mundo) -> None:
    _, corpo = m.post({"a": yaml_de("a", f"ferramentas: [vault_ler]\n# {CANARIO}\nvault:\n  limite_mb: 3\n")})
    bruto = m.audit_bruto()
    token = corpo["tokens_novos"]["a"]
    assert token not in bruto and CANARIO not in bruto and "admin.aplicar" in bruto
    assert "admin.token_emitir:a" in bruto
    assert m.infra.auditoria.verify().ok


def test_aplicacoes_concorrentes_nao_corrompem(m: Mundo) -> None:
    async def varias() -> list[int]:
        pedidos = [
            chamar(
                m.app,
                "POST",
                "/admin/aplicar",
                headers=AUTH,
                corpo=json.dumps({"politicas": {f"a{i}": yaml_de(f"a{i}")}}).encode(),
            )
            for i in range(6)
        ]
        return [r[0] for r in await asyncio.gather(*pedidos)]

    assert rodar(varias()) == [200] * 6
    assert len(m.vigentes) == 1 and len(list(m.pasta.glob("*.yaml"))) == 1
    assert sorted(m.vigentes) == sorted(p.stem for p in m.pasta.glob("*.yaml"))
