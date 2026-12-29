"""Testes da fumaça: parse do fumaca.yaml, regex em memória, resposta descartada."""

from pathlib import Path

import pytest
from casa_falsos import AGENTE, CANARIO, ExecutorFalso, RelogioFalso

from casa_agentes.fumaca import FumacaInvalida, Teste, carregar_testes, rodar_fumaca
from casa_agentes.tipos import Resultado


def _arq(tmp_path: Path, texto: str) -> Path:
    arq = tmp_path / "fumaca.yaml"
    arq.write_text(texto)
    return arq


def test_carrega_testes_validos(tmp_path: Path) -> None:
    testes = carregar_testes(
        _arq(
            tmp_path,
            "- pergunta: oi\n  espera_regex: wa_.*\n- pergunta: x\n  espera_regex: y\n  deve_negar: true\n",
        )
    )
    assert testes == [Teste("oi", "wa_.*", False), Teste("x", "y", True)]


@pytest.mark.parametrize(
    "texto",
    [
        "",
        "[]",
        "pergunta: x\n",
        "- pergunta: x\n",
        "- espera_regex: x\n",
        "- pergunta: x\n  espera_regex: y\n  extra: 1\n",
        "- pergunta: x\n  espera_regex: '('\n",
        "- pergunta: x\n  espera_regex: y\n  deve_negar: talvez\n",
        "- pergunta: ''\n  espera_regex: y\n",
        "- pergunta: --version\n  espera_regex: y\n",
        "- pergunta: " + "a" * 501 + "\n  espera_regex: y\n",
        "- pergunta: x\n  espera_regex: " + "a" * 201 + "\n",
        "- {pergunta: x, espera_regex: y}\n" * 21,
        ":::\n",
        "- pergunta: 12\n  espera_regex: y\n",
    ],
)
def test_fumaca_yaml_invalido(tmp_path: Path, texto: str) -> None:
    with pytest.raises(FumacaInvalida) as exc:
        carregar_testes(_arq(tmp_path, texto))
    assert exc.value.codigo == "fumaca_invalida"


def test_arquivo_inexistente_e_invalido(tmp_path: Path) -> None:
    with pytest.raises(FumacaInvalida):
        carregar_testes(tmp_path / "nao-existe.yaml")


def _rodar(testes: list[Teste], exe: ExecutorFalso) -> tuple[int, int]:
    r = rodar_fumaca(AGENTE, testes, exe, RelogioFalso())
    return r.passou, r.falhou


def test_regra_de_esperar_casa_ignorando_maiusculas() -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda _c: Resultado(0, "Tenho WA_BUSCAR")
    assert _rodar([Teste("p", "wa_buscar", False)], exe) == (1, 0)


def test_regra_de_negar_passa_quando_nao_casa_e_falha_quando_casa() -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda _c: Resultado(0, "só tenho wa_buscar")
    assert _rodar([Teste("p", "terminal", True)], exe) == (1, 0)
    exe.resposta = lambda _c: Resultado(0, "tenho terminal")
    assert _rodar([Teste("p", "terminal", True)], exe) == (0, 1)


@pytest.mark.parametrize("rc", [1, 124, 126, 127])
def test_comando_que_falha_ou_estoura_conta_como_falha_nos_dois_modos(rc: int) -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda _c: Resultado(rc, "")
    assert _rodar([Teste("p", "x", False), Teste("p", "x", True)], exe) == (0, 2)


def test_so_o_comeco_da_resposta_entra_na_regex() -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda _c: Resultado(0, "a" * (64 * 1024) + "terminal")
    assert _rodar([Teste("p", "terminal", True)], exe) == (1, 0)


def test_comando_e_timeout_passados_ao_executor() -> None:
    exe = ExecutorFalso()
    rodar_fumaca(AGENTE, [Teste("quantas ferramentas?", "x", False)], exe, RelogioFalso(), timeout=77.0)
    assert exe.chamadas == [(["hermes", "-p", AGENTE, "chat", "-q", "quantas ferramentas?"], 77.0)]


def test_duracao_e_momento_vem_do_relogio() -> None:
    rel = RelogioFalso()
    exe = ExecutorFalso()

    def responde(_c: object) -> Resultado:
        rel.dormir(3.0)
        return Resultado(0, "x")

    exe.resposta = responde
    r = rodar_fumaca(AGENTE, [Teste("p", "x", False)] * 2, exe, rel)
    assert r.duracao_s == 6.0 and r.quando.endswith("Z")


def test_resultado_nao_carrega_nem_mostra_a_resposta() -> None:
    exe = ExecutorFalso()
    exe.resposta = lambda _c: Resultado(0, f"x {CANARIO}")
    r = rodar_fumaca(AGENTE, [Teste("p", "x", False)], exe, RelogioFalso())
    assert CANARIO not in repr(r) and not hasattr(r, "saida")
    assert CANARIO not in repr(Resultado(0, CANARIO))


def test_nome_de_agente_ruim_nao_vira_argumento_do_hermes() -> None:
    exe = ExecutorFalso()
    with pytest.raises(FumacaInvalida):
        rodar_fumaca("-p;rm", [Teste("p", "x", False)], exe, RelogioFalso())
    assert exe.chamadas == []
