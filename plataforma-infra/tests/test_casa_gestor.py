"""Testes do gestor da casa com fakes: laço git -> validar -> broker -> aplicar -> fumaça -> status."""

import json
import logging
import stat
import threading
from pathlib import Path
from typing import Any

import pytest
from casa_falsos import (
    AGENTE,
    CANARIO,
    SHA_A,
    SHA_B,
    SHA_C,
    TOKEN_NOVO,
    AplicadorFalso,
    BrokerFalso,
    ExecutorFalso,
    GitFalso,
    RelogioFalso,
    SondaFalsa,
    ValidadorFalso,
    montar_repo,
)

from casa_agentes.gestor import (
    Caminhos,
    Dependencias,
    Gestor,
    ler_agentes_da_casa,
    ler_politicas,
)
from casa_agentes.status import montar_status
from casa_agentes.tipos import (
    BrokerIndisponivel,
    BrokerRecusou,
    ErroGestor,
    Resultado,
)


class Mundo:
    """Gestor montado só com fakes; `clone` é preenchido pelo GitFalso a cada `trazer`."""

    def __init__(self, raiz: Path) -> None:
        self.caminhos = Caminhos(
            clone=raiz / "clone", estado=raiz / "estado", segredos=raiz / "segredos", casa=raiz / "casa"
        )
        for p in (self.caminhos.estado, self.caminhos.segredos, self.caminhos.casa):
            p.mkdir()
        self.ordem: list[str] = []
        self.repo_agentes: tuple[str, ...] = (AGENTE,)
        self.git = GitFalso(lambda _commit: montar_repo(self.caminhos.clone, self.repo_agentes))
        self.validador = ValidadorFalso(self.ordem)
        self.aplicador = AplicadorFalso(self.ordem)
        self.broker = BrokerFalso(self.ordem)
        self.executor = ExecutorFalso()
        self.relogio = RelogioFalso()
        self.sonda = SondaFalsa()
        self.deps = Dependencias(
            git=self.git,
            validador=self.validador,
            aplicador=self.aplicador,
            broker=self.broker,
            executor=self.executor,
            relogio=self.relogio,
            sonda=self.sonda,
        )
        self.gestor = Gestor(self.caminhos, self.deps, espera_reconcile_s=45.0)

    def arquivo_estado(self) -> str:
        return (self.caminhos.estado / "gestor.json").read_text()

    def status(self) -> dict[str, Any]:
        return montar_status(self.gestor.status())

    def fumaca(self, nome: str = AGENTE) -> dict[str, Any]:
        agentes: list[dict[str, Any]] = self.status()["agentes"]
        resultado: dict[str, Any] = next(a["fumaca"] for a in agentes if a["nome"] == nome)
        return resultado


@pytest.fixture
def mundo(tmp_path: Path) -> Mundo:
    return Mundo(tmp_path)


def test_caminho_feliz_valida_empurra_politicas_aplica_espera_e_roda_a_fumaca(mundo: Mundo) -> None:
    mundo.gestor.passo()
    st = mundo.status()
    assert st["commit_aplicado"] == SHA_A and st["commit_remoto"] == SHA_A
    assert st["aplicado_em"] == "2027-01-15T08:00:00Z"
    assert st["erro_validacao_curto"] is None
    assert mundo.validador.raizes == [mundo.caminhos.clone]
    assert list(mundo.broker.chamadas[0]) == [AGENTE] and "ferramentas" in mundo.broker.chamadas[0][AGENTE]
    repo, casa, estado, segredos = mundo.aplicador.chamadas[0]
    assert (repo, casa, estado) == (mundo.caminhos.clone, mundo.caminhos.casa, mundo.caminhos.estado)
    assert segredos == mundo.caminhos.segredos
    assert mundo.relogio.dormidas[0] == 45.0
    assert len(mundo.executor.chamadas) == 2
    assert mundo.executor.chamadas[0][0][:5] == ["hermes", "-p", AGENTE, "chat", "-q"]
    assert mundo.fumaca() == {"passou": 2, "falhou": 0, "quando": "2027-01-15T08:00:45Z"}


def test_ordem_validar_broker_aplicar(mundo: Mundo) -> None:
    mundo.gestor.passo()
    assert mundo.ordem == ["validar", "broker", "aplicar"]
    assert mundo.git.chamadas == ["buscar", "trazer:a"]


def test_token_novo_gravado_0600_no_segredo_da_casa(mundo: Mundo) -> None:
    mundo.gestor.passo()
    arq = mundo.caminhos.segredos / "tokens" / AGENTE
    assert arq.read_text() == TOKEN_NOVO
    assert stat.S_IMODE(arq.stat().st_mode) == 0o600
    assert not list(arq.parent.glob("*.novo")), "gravação atômica não deixa temporário"


def test_token_nunca_vai_para_o_estado_nem_para_o_status(mundo: Mundo) -> None:
    mundo.gestor.passo()
    assert TOKEN_NOVO not in mundo.arquivo_estado()
    assert TOKEN_NOVO not in json.dumps(mundo.status())


def test_sem_mudanca_no_main_nao_faz_nada(mundo: Mundo) -> None:
    mundo.gestor.passo()
    mundo.executor.chamadas.clear()
    mundo.gestor.passo()
    assert len(mundo.validador.raizes) == 1 and len(mundo.broker.chamadas) == 1
    assert len(mundo.aplicador.chamadas) == 1
    assert mundo.executor.chamadas == [], "a fumaça só roda quando o commit muda"


def test_commit_novo_roda_tudo_de_novo_e_a_fumaca_de_novo(mundo: Mundo) -> None:
    mundo.gestor.passo()
    mundo.git.remoto = SHA_B
    mundo.broker.tokens_novos = {}
    mundo.gestor.passo()
    assert mundo.status()["commit_aplicado"] == SHA_B
    assert len(mundo.validador.raizes) == 2 and len(mundo.executor.chamadas) == 4


def test_main_invalido_nao_aplica_nada_e_mantem_a_versao_anterior(mundo: Mundo) -> None:
    mundo.gestor.passo()
    mundo.git.remoto = SHA_B
    mundo.validador.erros = ["toolset_proibido"]
    mundo.gestor.passo()
    st = mundo.status()
    assert st["commit_aplicado"] == SHA_A, "mantém a versão anterior"
    assert st["commit_remoto"] == SHA_B
    assert st["erro_validacao_curto"] == "toolset_proibido"
    assert len(mundo.broker.chamadas) == 1 and len(mundo.aplicador.chamadas) == 1
    assert len(mundo.executor.chamadas) == 2, "sem fumaça nova"


def test_commit_recusado_nao_e_revalidado_ate_o_main_mudar(mundo: Mundo) -> None:
    mundo.validador.erros = ["soul_grande"]
    mundo.gestor.passo()
    mundo.gestor.passo()
    assert len(mundo.validador.raizes) == 1
    assert mundo.status()["erro_validacao_curto"] == "soul_grande"
    mundo.validador.erros = []
    mundo.git.remoto = SHA_C
    mundo.gestor.passo()
    st = mundo.status()
    assert st["commit_aplicado"] == SHA_C and st["erro_validacao_curto"] is None


def test_erro_do_validador_so_sai_como_codigo_enumerado(mundo: Mundo) -> None:
    mundo.validador.erros = [f"texto livre com {CANARIO}"]
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "erro_validacao"
    mundo.git.remoto = SHA_B
    mundo.validador.erros = [f"segredo: {CANARIO}"]
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "segredo"
    assert CANARIO not in mundo.arquivo_estado()


def test_validador_que_quebra_e_indisponivel_e_tenta_de_novo(mundo: Mundo) -> None:
    mundo.validador.excecao = RuntimeError(CANARIO)
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "validador_indisponivel"
    mundo.gestor.passo()
    assert len(mundo.validador.raizes) == 2, "falha transitória: tenta no ciclo seguinte"
    assert mundo.aplicador.chamadas == []
    mundo.validador.excecao = None
    mundo.gestor.passo()
    assert mundo.status()["commit_aplicado"] == SHA_A


def test_politica_recusada_pelo_broker_mantem_a_anterior_e_nao_aplica(mundo: Mundo) -> None:
    mundo.gestor.passo()
    mundo.git.remoto = SHA_B
    mundo.broker.excecao = BrokerRecusou()
    mundo.gestor.passo()
    st = mundo.status()
    assert st["erro_validacao_curto"] == "politica_recusada"
    assert st["commit_aplicado"] == SHA_A
    assert len(mundo.aplicador.chamadas) == 1
    mundo.gestor.passo()
    assert len(mundo.broker.chamadas) == 2, "recusa por conteúdo: não insiste no mesmo commit"


def test_broker_fora_do_ar_tenta_de_novo_no_ciclo_seguinte(mundo: Mundo) -> None:
    mundo.broker.excecao = BrokerIndisponivel()
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "broker_indisponivel"
    assert mundo.status()["commit_aplicado"] is None
    mundo.broker.excecao = None
    mundo.gestor.passo()
    st = mundo.status()
    assert st["commit_aplicado"] == SHA_A and st["erro_validacao_curto"] is None


def test_aplicar_que_falha_vira_codigo_sem_o_texto_e_tenta_de_novo(
    mundo: Mundo, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    mundo.aplicador.excecao = ValueError(f"falhou lendo {CANARIO}")
    with caplog.at_level(logging.DEBUG):
        mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "aplicar_falhou"
    assert CANARIO not in caplog.text and CANARIO not in mundo.arquivo_estado()
    saida = capsys.readouterr()
    assert CANARIO not in saida.out + saida.err
    mundo.aplicador.excecao = None
    mundo.broker.tokens_novos = {}
    mundo.gestor.passo()
    assert mundo.status()["commit_aplicado"] == SHA_A
    token = (mundo.caminhos.segredos / "tokens" / AGENTE).read_text()
    assert token == TOKEN_NOVO, "o token (entregue uma vez só) sobrevive à falha do aplicar"


def test_git_falhando_nao_valida_nada(mundo: Mundo) -> None:
    mundo.git.falha = True
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "git_falhou"
    assert mundo.validador.raizes == [] and mundo.git.chamadas == ["buscar"]


def test_erro_do_git_some_quando_volta(mundo: Mundo) -> None:
    mundo.gestor.passo()
    mundo.git.falha = True
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "git_falhou"
    mundo.git.falha = False
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] is None


def test_token_invalido_do_broker_e_recusado_mas_os_validos_sao_gravados(mundo: Mundo) -> None:
    mundo.broker.tokens_novos = {AGENTE: TOKEN_NOVO, "../fora": TOKEN_NOVO, "outro-agente": "curto"}
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "token_invalido"
    pasta = mundo.caminhos.segredos / "tokens"
    assert [p.name for p in pasta.iterdir()] == [AGENTE]
    assert not (mundo.caminhos.segredos / "fora").exists()


def test_sha_remoto_malformado_e_falha_de_git(mundo: Mundo) -> None:
    mundo.git.remoto = "main; rm -rf /"
    mundo.gestor.passo()
    assert mundo.status()["erro_validacao_curto"] == "git_falhou"
    assert mundo.status()["commit_remoto"] is None


def test_agente_removido_do_casa_yaml_fica_inativo_e_sem_fumaca(mundo: Mundo) -> None:
    mundo.repo_agentes = (AGENTE, "agente-novo")
    mundo.broker.tokens_novos = {}
    mundo.aplicador.agentes = [
        {"nome": AGENTE, "ok": True},
        {"nome": "agente-novo", "ok": False, "erro_curto": "config_invalida"},
        {"nome": "agente-velho", "ok": True},
    ]
    mundo.gestor.passo()
    por_nome = {a["nome"]: a for a in mundo.status()["agentes"]}
    assert set(por_nome) == {AGENTE, "agente-novo", "agente-velho"}
    assert por_nome[AGENTE]["ativo"] and por_nome[AGENTE]["aplicado_ok"]
    assert por_nome["agente-novo"]["ativo"] and not por_nome["agente-novo"]["aplicado_ok"]
    assert not por_nome["agente-velho"]["ativo"]
    rodaram = {c[0][2] for c in mundo.executor.chamadas}
    assert rodaram == {AGENTE}, "só agente ativo e aplicado roda fumaça"


def test_fumaca_invalida_conta_como_falha_do_agente(mundo: Mundo) -> None:
    original = mundo.git.escrever

    def escreve_fumaca_quebrada(commit: str) -> None:
        original(commit)
        arq = mundo.caminhos.clone / "perfis-operadores" / "agentes" / AGENTE / "fumaca.yaml"
        arq.write_text("- x: 1\n")

    mundo.git.escrever = escreve_fumaca_quebrada
    mundo.gestor.passo()
    fumaca = mundo.fumaca()
    assert (fumaca["passou"], fumaca["falhou"]) == (0, 1)
    assert mundo.executor.chamadas == []


def test_canario_na_resposta_do_agente_nunca_aparece_em_lugar_nenhum(
    mundo: Mundo, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    mundo.executor.resposta = lambda cmd: Resultado(0, f"minhas ferramentas: wa_buscar {CANARIO} {cmd[-1]}")
    with caplog.at_level(logging.DEBUG):
        mundo.gestor.passo()
    assert mundo.fumaca()["passou"] >= 1
    assert CANARIO not in json.dumps(mundo.status())
    assert CANARIO not in caplog.text
    saida = capsys.readouterr()
    assert CANARIO not in saida.out + saida.err
    for pasta in (mundo.caminhos.estado, mundo.caminhos.segredos, mundo.caminhos.casa):
        for arq in pasta.rglob("*"):
            if arq.is_file():
                assert CANARIO not in arq.read_text(errors="replace"), arq
    assert CANARIO not in repr(mundo.gestor.status())


def test_fumaca_com_regras_de_negar_e_de_esperar(mundo: Mundo) -> None:
    mundo.executor.resposta = lambda _cmd: Resultado(0, "tenho wa_buscar e execute_code")
    mundo.gestor.passo()
    fumaca = mundo.fumaca()
    # 1º espera wa_buscar (casa: passou); 2º deve_negar com execute_code presente (falhou)
    assert (fumaca["passou"], fumaca["falhou"]) == (1, 1)


def test_fumaca_roda_depois_da_espera_do_reconcile(mundo: Mundo) -> None:
    quando: list[float] = []

    def responde(_cmd: object) -> Resultado:
        quando.append(mundo.relogio.t)
        return Resultado(0, "wa_buscar")

    mundo.executor.resposta = responde
    mundo.gestor.passo()
    assert mundo.relogio.dormidas[0] == 45.0
    assert quando and all(q >= 1_800_000_045.0 for q in quando)


def test_gateway_rodando_e_reinicios_contados_ao_cair_e_voltar(mundo: Mundo) -> None:
    mundo.gestor.passo()
    assert mundo.status()["gateway"] == {"rodando": True, "reinicios": 0}
    mundo.sonda.valor = False
    assert mundo.status()["gateway"] == {"rodando": False, "reinicios": 0}
    mundo.sonda.valor = True
    assert mundo.status()["gateway"] == {"rodando": True, "reinicios": 1}
    mundo.gestor.passo()
    assert json.loads(mundo.arquivo_estado())["gateway"] == {"rodando": True, "reinicios": 1}
    novo = Gestor(mundo.caminhos, mundo.deps)
    assert novo.status()["gateway"]["reinicios"] == 1, "contagem sobrevive a reinício do gestor"


def test_sonda_que_quebra_conta_como_gateway_fora(mundo: Mundo) -> None:
    mundo.sonda.excecao = OSError(CANARIO)
    mundo.gestor.passo()
    assert mundo.status()["gateway"]["rodando"] is False


def test_status_responde_enquanto_o_ciclo_espera_a_fumaca(mundo: Mundo) -> None:
    dentro = threading.Event()
    liberar = threading.Event()

    def trava(_cmd: object) -> Resultado:
        dentro.set()
        assert liberar.wait(10)
        return Resultado(0, "wa_buscar")

    mundo.executor.resposta = trava
    t = threading.Thread(target=mundo.gestor.passo)
    t.start()
    try:
        assert dentro.wait(10)
        st = mundo.status()  # o ciclo está parado dentro da fumaça: o status não pode travar
        assert st["commit_aplicado"] == SHA_A
    finally:
        liberar.set()
        t.join(10)
    assert not t.is_alive()


def test_estado_sobrevive_a_reinicio_do_gestor(mundo: Mundo) -> None:
    mundo.gestor.passo()
    novo = Gestor(mundo.caminhos, mundo.deps)
    assert montar_status(novo.status())["commit_aplicado"] == SHA_A
    novo.passo()
    assert len(mundo.aplicador.chamadas) == 1, "mesmo commit: nada a refazer"


def test_laco_sobrevive_a_excecao_e_dorme_em_fatias(mundo: Mundo) -> None:
    mundo.git.explodir_uma_vez = RuntimeError(CANARIO)
    ciclos: list[int] = []
    original = mundo.gestor.passo

    def passo_contado() -> None:
        ciclos.append(1)
        original()

    mundo.gestor.passo = passo_contado  # type: ignore[method-assign]
    mundo.gestor.rodar(2.5, lambda: len(ciclos) >= 2 and len(mundo.relogio.dormidas) >= 3)
    assert len(ciclos) == 2
    assert mundo.relogio.dormidas[:3] == [1.0, 1.0, 0.5]
    assert mundo.status()["commit_aplicado"] == SHA_A, "o 2º ciclo funcionou depois da exceção do 1º"


def test_avisos_de_telegram_vem_do_aplicado_json_e_nao_derrubam_o_agente(mundo: Mundo) -> None:
    mundo.aplicador.agentes = [
        {"nome": AGENTE, "ok": False, "erro_curto": "telegram_sem_token", "ativo": True},
    ]
    mundo.gestor.passo()
    ag = mundo.status()["agentes"][0]
    assert ag["avisos"] == ["telegram_sem_token"] and ag["aplicado_ok"] is True
    assert len(mundo.executor.chamadas) == 2, "sem canal, o agente ainda passa pela fumaça (CLI interno)"


def test_avisos_em_lista_so_aceitam_os_codigos_enumerados(mundo: Mundo) -> None:
    mundo.aplicador.agentes = [
        {"nome": AGENTE, "ok": True, "avisos": ["telegram_sem_dono", f"x {CANARIO}", "telegram_sem_token"]},
    ]
    mundo.gestor.passo()
    assert mundo.status()["agentes"][0]["avisos"] == ["telegram_sem_dono", "telegram_sem_token"]
    assert CANARIO not in mundo.arquivo_estado()


def test_erro_real_do_aplicador_nao_vira_aviso_nem_ok(mundo: Mundo) -> None:
    mundo.aplicador.agentes = [{"nome": AGENTE, "ok": False, "erro_curto": "erro_escrita"}]
    mundo.gestor.passo()
    ag = mundo.status()["agentes"][0]
    assert ag["avisos"] == [] and ag["aplicado_ok"] is False
    assert mundo.executor.chamadas == []


def test_sem_resumo_em_memoria_vale_o_aplicado_json_do_estado(mundo: Mundo) -> None:
    def aplica_e_grava(*_args: object) -> dict[str, Any]:
        mundo.ordem.append("aplicar")
        registro = {
            "commit": SHA_A,
            "quando": "x",
            "agentes": [{"nome": AGENTE, "ok": True, "avisos": ["telegram_sem_dono"]}],
        }
        (mundo.caminhos.estado / "aplicado.json").write_text(json.dumps(registro))
        return {}

    mundo.aplicador.aplicar = aplica_e_grava  # type: ignore[method-assign]
    mundo.gestor.passo()
    ag = mundo.status()["agentes"][0]
    assert ag["aplicado_ok"] is True and ag["avisos"] == ["telegram_sem_dono"]


def test_aplicado_json_ilegivel_deixa_a_lista_de_agentes_sem_ok(mundo: Mundo) -> None:
    mundo.aplicador.aplicar = lambda *_a: {}  # type: ignore[method-assign]
    (mundo.caminhos.estado / "aplicado.json").write_text("lixo")
    mundo.gestor.passo()
    assert mundo.status()["agentes"][0]["aplicado_ok"] is False


def test_laco_para_quando_pedido_sem_dormir(mundo: Mundo) -> None:
    mundo.gestor.rodar(300, lambda: True)
    assert mundo.git.chamadas == [] and mundo.relogio.dormidas == []


# --- leitura do repo
def test_politicas_do_repo(tmp_path: Path) -> None:
    montar_repo(tmp_path, ("agente-a", "agente-b"))
    assert sorted(ler_politicas(tmp_path)) == ["agente-a", "agente-b"]
    assert ler_agentes_da_casa(tmp_path) == ["agente-a", "agente-b"]


def test_politica_com_nome_ruim_e_recusada(tmp_path: Path) -> None:
    montar_repo(tmp_path, ("agente-a",))
    pasta = tmp_path / "plataforma-infra" / "deploy" / "politicas"
    (pasta / "Maiuscula.yaml").write_text("x: 1\n")
    with pytest.raises(ErroGestor) as e:
        ler_politicas(tmp_path)
    assert e.value.codigo == "repo_invalido" and not e.value.transitorio


def test_politica_que_e_link_simbolico_e_recusada(tmp_path: Path) -> None:
    montar_repo(tmp_path, ("agente-a",))
    pasta = tmp_path / "plataforma-infra" / "deploy" / "politicas"
    (pasta / "agente-b.yaml").symlink_to(tmp_path / "perfis-operadores" / "casa.yaml")
    with pytest.raises(ErroGestor):
        ler_politicas(tmp_path)


def test_politica_grande_demais_e_recusada(tmp_path: Path) -> None:
    montar_repo(tmp_path, ("agente-a",), politicas={"agente-a": "x: " + "a" * 70_000})
    with pytest.raises(ErroGestor):
        ler_politicas(tmp_path)


def test_sem_politicas_e_recusado(tmp_path: Path) -> None:
    montar_repo(tmp_path, ("agente-a",), politicas={})
    with pytest.raises(ErroGestor):
        ler_politicas(tmp_path)


@pytest.mark.parametrize("conteudo", ["agentes: nao-e-lista\n", "agentes: [Maiusculo]\n", "- x\n", ":::\n"])
def test_casa_yaml_malformado_e_recusado(tmp_path: Path, conteudo: str) -> None:
    montar_repo(tmp_path)
    (tmp_path / "perfis-operadores" / "casa.yaml").write_text(conteudo)
    with pytest.raises(ErroGestor):
        ler_agentes_da_casa(tmp_path)
