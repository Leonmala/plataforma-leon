"""Gestor da casa (sem LLM): git -> validar -> broker -> aplicar -> fumaça -> status.

Um ciclo (`Gestor.passo`):
  1. `git fetch` do main público; se o commit remoto é o já aplicado (ou o já recusado), nada a fazer.
  2. deixa o clone nesse commit e roda o validador EMBUTIDO na imagem (nunca o do clone). Inválido: não aplica
     nada, mantém a versão anterior e registra só o código no status.
  3. empurra as políticas do repo para o broker (`POST /admin/aplicar`); recusa = nada muda, código no status.
  4. grava os tokens novos (uma vez só: o broker não os repete) em segredos/casa/tokens/<agente> (0600).
  5. aplica (peça 1), espera o reconcile do Hermes e roda a fumaça (só quando o commit muda).
Falha transitória (git, broker fora, aplicar) é tentada de novo no ciclo seguinte; recusa por conteúdo
(validação, política) só quando o commit remoto mudar.
"""

import json
import logging
import signal
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from casa_agentes.estado import RepositorioEstado, escrever_atomico
from casa_agentes.fumaca import FumacaInvalida, carregar_testes, rodar_fumaca
from casa_agentes.tipos import (
    AVISOS_DE_CANAL,
    NOME_AGENTE,
    SHA_GIT,
    TOKEN,
    Aplicador,
    Broker,
    ErroGestor,
    ErroGit,
    Executor,
    Git,
    Relogio,
    SondaGateway,
    Validador,
    codigo_seguro,
    momento_utc,
)

log = logging.getLogger("casa.gestor")

PASTA_PERFIS = Path("perfis-operadores")
PASTA_POLITICAS = Path("plataforma-infra") / "deploy" / "politicas"
MAX_POLITICA = 64 * 1024
ARQUIVO_APLICADO = "aplicado.json"  # escrito pelo aplicador em estado/
ESPERA_RECONCILE_S = 45.0


def _avisos_do_item(item: Mapping[str, Any]) -> list[str]:
    """Códigos de canal enumerados do item do aplicado.json (campo `erro_curto` e/ou lista `avisos`)."""
    achados: set[str] = set()
    curto = item.get("erro_curto")
    if isinstance(curto, str) and curto in AVISOS_DE_CANAL:
        achados.add(curto)
    lista = item.get("avisos")
    if isinstance(lista, list):
        achados.update(a for a in lista if isinstance(a, str) and a in AVISOS_DE_CANAL)
    return sorted(achados)


class RepoInvalido(ErroGestor):
    def __init__(self) -> None:
        super().__init__("repo_invalido", transitorio=False)


@dataclass(frozen=True)
class Caminhos:
    clone: Path  # clone do repo público (volume do gestor)
    estado: Path  # estado do gestor e aplicado.json (volume do gestor)
    # segredos do gestor (volume dele): admin-token, status-token, chave-llm, leon-telegram-id,
    # <agente>/telegram-token e tokens/<agente> (os do broker). O aplicador lê só o que conhece.
    segredos: Path
    casa: Path  # volume da casa (perfis dos agentes), compartilhado só com a casa


@dataclass(frozen=True)
class Dependencias:
    git: Git
    validador: Validador
    aplicador: Aplicador
    broker: Broker
    executor: Executor
    relogio: Relogio
    sonda: SondaGateway


def ler_agentes_da_casa(clone: Path) -> list[str]:
    """Agentes do `casa.yaml` (ordem do arquivo). Chamado só depois de o validador aprovar o commit."""
    arq = clone / PASTA_PERFIS / "casa.yaml"
    try:
        dados = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        raise RepoInvalido from None
    nomes = dados.get("agentes") if isinstance(dados, dict) else None
    if not isinstance(nomes, list) or not all(isinstance(n, str) and NOME_AGENTE.fullmatch(n) for n in nomes):
        raise RepoInvalido
    return list(nomes)


def ler_politicas(clone: Path) -> dict[str, str]:
    """Políticas do repo (uma por agente) como texto, para o broker validar com o código dele."""
    pasta = clone / PASTA_POLITICAS
    politicas: dict[str, str] = {}
    try:
        arquivos = sorted(pasta.glob("*.yaml"))
    except OSError:
        raise RepoInvalido from None
    for arq in arquivos:
        if arq.is_symlink() or not arq.is_file() or not NOME_AGENTE.fullmatch(arq.stem):
            raise RepoInvalido
        try:
            if arq.stat().st_size > MAX_POLITICA:
                raise RepoInvalido
            politicas[arq.stem] = arq.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise RepoInvalido from None
    if not politicas:
        raise RepoInvalido
    return politicas


class Gestor:
    def __init__(
        self,
        caminhos: Caminhos,
        deps: Dependencias,
        espera_reconcile_s: float = ESPERA_RECONCILE_S,
        timeout_fumaca_s: float = 120.0,
    ) -> None:
        self.c = caminhos
        self.d = deps
        self.espera_reconcile_s = espera_reconcile_s
        self.timeout_fumaca_s = timeout_fumaca_s
        self.repo = RepositorioEstado(caminhos.estado)
        self._trava_gateway = threading.Lock()  # o status (thread HTTP) e o ciclo sondam o gateway
        self._recusado: str | None = (
            None  # commit recusado por CONTEÚDO (só em memória: nova imagem reavalia)
        )
        self._gw_ja_rodou = False
        self._gw_caiu = False
        gw0 = self.repo.carregar()["gateway"]
        reinicios0 = gw0.get("reinicios", 0) if isinstance(gw0, dict) else 0
        self._gw_reinicios = reinicios0 if isinstance(reinicios0, int) and reinicios0 >= 0 else 0

    # --- status ------------------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """Estado atual (lido do disco, que é trocado atomicamente) com o gateway sondado agora.

        Não toma trava do ciclo: ele espera o reconcile e roda a fumaça (minutos); o status não pode travar.
        """
        est = self.repo.carregar()
        est["gateway"] = self._sondar_gateway()
        return est

    def _sondar_gateway(self) -> dict[str, Any]:
        """rodando agora e reinicios (reinício = o gestor viu o gateway cair e voltar)."""
        try:
            rodando = bool(self.d.sonda.rodando())
        except Exception:  # noqa: BLE001 (sonda que falha conta como gateway fora)
            rodando = False
        with self._trava_gateway:
            if rodando:
                if self._gw_caiu:
                    self._gw_reinicios += 1
                    self._gw_caiu = False
                self._gw_ja_rodou = True
            elif self._gw_ja_rodou:
                self._gw_caiu = True
            return {"rodando": rodando, "reinicios": self._gw_reinicios}

    # --- ciclo -------------------------------------------------------------------------------------
    def passo(self) -> None:
        """Um ciclo completo (uma thread só o executa); ErroGestor vira código no status."""
        est = self.repo.carregar()
        try:
            self._ciclo(est)
        except ErroGestor as exc:
            est["erro_validacao_curto"] = exc.codigo
            if not exc.transitorio and est["commit_remoto"]:
                self._recusado = est["commit_remoto"]
            log.warning("ciclo codigo=%s", exc.codigo)
        est["gateway"] = self._sondar_gateway()
        self.repo.salvar(est)

    def _ciclo(self, est: dict[str, Any]) -> None:
        remoto = self.d.git.buscar()
        if not SHA_GIT.fullmatch(remoto):
            raise ErroGit
        est["commit_remoto"] = remoto
        if remoto == est["commit_aplicado"]:
            est["erro_validacao_curto"] = None
            return
        if remoto == self._recusado:
            return  # mesmo commit já recusado: o erro registrado continua valendo
        self._recusado = None
        est["erro_validacao_curto"] = None
        self.d.git.trazer(remoto)
        self._validar()
        politicas = ler_politicas(self.c.clone)
        agentes_casa = ler_agentes_da_casa(self.c.clone)
        resposta = self.d.broker.aplicar(politicas)
        self._guardar_tokens(resposta.tokens_novos)
        resumo = self._aplicar()
        agora = momento_utc(self.d.relogio.agora())
        est["commit_aplicado"] = remoto
        est["aplicado_em"] = agora
        est["agentes"] = self._agentes_do_resumo(agentes_casa, resumo)
        self.repo.salvar(est)  # o commit já está aplicado: a fumaça (lenta) não pode desfazer isso
        log.info("aplicado commit=%s", remoto)
        self.d.relogio.dormir(self.espera_reconcile_s)  # o Hermes serve o perfil novo em até ~30 s
        self._fumaca(est)

    def _validar(self) -> None:
        try:
            erros = self.d.validador.validar(self.c.clone)
        except Exception:  # noqa: BLE001 (validador que quebra = indisponível, não "inválido")
            raise ErroGestor("validador_indisponivel", transitorio=True) from None
        if erros:
            codigo = codigo_seguro(erros[0], "erro_validacao")
            raise ErroGestor(codigo, transitorio=codigo == "validador_indisponivel")

    def _guardar_tokens(self, tokens: Mapping[str, str]) -> None:
        """Grava cada token novo (0600). O broker só o entrega uma vez: grava antes de tudo."""
        invalido = False
        for agente, token in tokens.items():
            if not NOME_AGENTE.fullmatch(agente) or not TOKEN.fullmatch(token):
                invalido = True
                continue
            escrever_atomico(self.c.segredos / "tokens" / agente, token, 0o600)
        if invalido:
            raise ErroGestor("token_invalido", transitorio=True)

    def _aplicar(self) -> dict[str, Any]:
        try:
            resumo = self.d.aplicador.aplicar(self.c.clone, self.c.casa, self.c.estado, self.c.segredos)
        except Exception:  # noqa: BLE001 (o texto do erro pode ter conteúdo: só o código sai)
            raise ErroGestor("aplicar_falhou", transitorio=True) from None
        resumo = resumo if isinstance(resumo, dict) else {}
        if not isinstance(resumo.get("agentes"), list):
            return self._ler_aplicado_json()  # sem resumo em memória: vale o que o aplicador gravou
        return resumo

    def _ler_aplicado_json(self) -> dict[str, Any]:
        try:
            dados = json.loads((self.c.estado / ARQUIVO_APLICADO).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return dados if isinstance(dados, dict) else {}

    @staticmethod
    def _agentes_do_resumo(agentes_casa: list[str], resumo: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Projeta o resumo do aplicador: nome, ok e SÓ os avisos de canal enumerados (nunca texto livre)."""
        ok: dict[str, bool] = {}
        avisos: dict[str, list[str]] = {}
        lista = resumo.get("agentes")
        if isinstance(lista, list):
            for item in lista:
                if not isinstance(item, Mapping) or not isinstance(item.get("nome"), str):
                    continue
                nome = item["nome"]
                achados = _avisos_do_item(item)
                avisos[nome] = achados
                # aviso de canal não derruba o agente: ele fica aplicado, só sem aquele canal
                curto = item.get("erro_curto")
                so_aviso = isinstance(curto, str) and curto in AVISOS_DE_CANAL
                ok[nome] = item.get("ok") is True or so_aviso
        nomes = [*agentes_casa, *[n for n in ok if n not in agentes_casa and NOME_AGENTE.fullmatch(n)]]
        return [
            {
                "nome": n,
                "ativo": n in agentes_casa,
                "aplicado_ok": ok.get(n, False),
                "avisos": avisos.get(n, []),
                "fumaca": {"passou": 0, "falhou": 0, "quando": None},
            }
            for n in nomes
        ]

    def _fumaca(self, est: dict[str, Any]) -> None:
        for ag in est["agentes"]:
            if not (ag["ativo"] and ag["aplicado_ok"]):
                continue
            arquivo = self.c.clone / PASTA_PERFIS / "agentes" / ag["nome"] / "fumaca.yaml"
            try:
                testes = carregar_testes(arquivo)
                r = rodar_fumaca(ag["nome"], testes, self.d.executor, self.d.relogio, self.timeout_fumaca_s)
                ag["fumaca"] = {"passou": r.passou, "falhou": r.falhou, "quando": r.quando}
                log.info("fumaca agente=%s passou=%d falhou=%d", ag["nome"], r.passou, r.falhou)
            except FumacaInvalida:
                quando = momento_utc(self.d.relogio.agora())
                ag["fumaca"] = {"passou": 0, "falhou": 1, "quando": quando}
                log.warning("fumaca agente=%s codigo=fumaca_invalida", ag["nome"])
            self.repo.salvar(est)

    # --- laço --------------------------------------------------------------------------------------
    def rodar(self, intervalo_s: float, parar: Callable[[], bool]) -> None:
        """Repete `passo` a cada `intervalo_s` até `parar()`. Nenhuma exceção derruba o laço."""
        while not parar():
            try:
                self.passo()
            except Exception:  # noqa: BLE001 (o laço sobrevive; nunca registra o texto da exceção)
                log.error("ciclo codigo=erro_interno")
            restante = intervalo_s
            while restante > 0 and not parar():
                fatia = min(1.0, restante)
                self.d.relogio.dormir(fatia)
                restante -= fatia


def instalar_sinais(parar: threading.Event) -> None:
    """SIGTERM/SIGINT pedem parada limpa (o docker stop não precisa esperar o ciclo seguinte)."""

    def _tratador(_sinal: int, _quadro: object) -> None:
        parar.set()

    signal.signal(signal.SIGTERM, _tratador)
    signal.signal(signal.SIGINT, _tratador)
