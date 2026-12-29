"""Validador da planta da casa: um teste por regra (esquema, nomes, toolsets, SOUL, segredos, política)."""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from casa_agentes.constantes import (
    PLATAFORMAS_CONHECIDAS,
    TOOLSETS_NUCLEO,
    TOOLSETS_PERMITIDOS,
)
from casa_agentes.validar import carregar_planta, validar

REPO = Path(__file__).resolve().parents[2]


def codigos(raiz: Path) -> list[str]:
    return sorted(e.codigo for e in validar(raiz))


def agente(raiz: Path, nome: str = "mkt-teste") -> Path:
    return raiz / "perfis-operadores" / "agentes" / nome


def reescrever(arquivo: Path, antigo: str, novo: str) -> None:
    texto = arquivo.read_text(encoding="utf-8")
    assert antigo in texto
    arquivo.write_text(texto.replace(antigo, novo), encoding="utf-8")


def test_planta_valida_nao_tem_erro(raiz_valida: Path) -> None:
    assert validar(raiz_valida) == []
    planta, erros = carregar_planta(raiz_valida)
    assert erros == []
    assert [a.nome for a in planta.agentes] == ["mkt-teste", "suporte-teste"]
    assert planta.agentes[0].memoria_ligada is True
    assert planta.agentes[0].perfil_usuario is False


def test_planta_real_do_repositorio_e_valida() -> None:
    assert [str(e) for e in validar(REPO)] == []


# ---------- casa.yaml ----------


def test_casa_yaml_ausente(raiz_valida: Path) -> None:
    (raiz_valida / "perfis-operadores" / "casa.yaml").unlink()
    assert "estrutura" in codigos(raiz_valida)


def test_casa_yaml_versao_errada(raiz_valida: Path) -> None:
    reescrever(raiz_valida / "perfis-operadores" / "casa.yaml", "versao: 1", "versao: 2")
    assert "esquema" in codigos(raiz_valida)


def test_casa_yaml_chave_desconhecida(raiz_valida: Path) -> None:
    arq = raiz_valida / "perfis-operadores" / "casa.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + "extra: 1\n", encoding="utf-8")
    assert "chave_desconhecida" in codigos(raiz_valida)


def test_casa_yaml_agente_repetido(raiz_valida: Path) -> None:
    reescrever(
        raiz_valida / "perfis-operadores" / "casa.yaml",
        "[mkt-teste, suporte-teste]",
        "[mkt-teste, mkt-teste]",
    )
    assert "esquema" in codigos(raiz_valida)


def test_yaml_com_chave_duplicada_e_invalido(raiz_valida: Path) -> None:
    arq = agente(raiz_valida) / "agente.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + "descricao: outra\n", encoding="utf-8")
    assert "yaml_invalido" in codigos(raiz_valida)


def test_agente_listado_sem_pasta(raiz_valida: Path) -> None:
    reescrever(
        raiz_valida / "perfis-operadores" / "casa.yaml", "suporte-teste]", "suporte-teste, fantasma-teste]"
    )
    assert "agente_sem_pasta" in codigos(raiz_valida)


def test_pasta_de_agente_fora_do_casa_yaml(raiz_valida: Path) -> None:
    pasta = agente(raiz_valida, "sobrando")
    pasta.mkdir(parents=True)
    (pasta / "SOUL.md").write_text("x\n", encoding="utf-8")
    assert "agente_fora_do_casa" in codigos(raiz_valida)


# ---------- agente.yaml ----------


def test_agente_yaml_chave_desconhecida(raiz_valida: Path) -> None:
    arq = agente(raiz_valida) / "agente.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + "terminal: true\n", encoding="utf-8")
    assert "chave_desconhecida" in codigos(raiz_valida)


def test_chave_desconhecida_aninhada(raiz_valida: Path) -> None:
    reescrever(agente(raiz_valida) / "agente.yaml", "vault: {ligado: false}", "vault: {ligado: false, x: 1}")
    assert "chave_desconhecida" in codigos(raiz_valida)


def test_nome_diferente_da_pasta(raiz_valida: Path) -> None:
    reescrever(agente(raiz_valida) / "agente.yaml", "nome: mkt-teste", "nome: outro-nome")
    assert "nome_divergente" in codigos(raiz_valida)


@pytest.mark.parametrize("ruim", ["Mkt-Teste", "ab", "1abc", "a_b_c", "a" * 40, "../x"])
def test_nome_fora_do_padrao(raiz_valida: Path, ruim: str) -> None:
    arq = raiz_valida / "perfis-operadores" / "casa.yaml"
    arq.write_text(f'versao: 1\nagentes: ["{ruim}"]\n', encoding="utf-8")
    assert "nome_invalido" in codigos(raiz_valida)


@pytest.mark.parametrize(
    "toolsets",
    [
        "[terminal]",
        "[all]",
        '["*"]',
        "[hermes-cli]",
        "[mcp-broker, web]",
        "[mcp-broker, file, memory]",
        "[hermes-gateway]",
    ],
)
def test_toolset_proibido(raiz_valida: Path, toolsets: str) -> None:
    arq = agente(raiz_valida) / "agente.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + f"toolsets: {toolsets}\n", encoding="utf-8")
    assert "toolset_proibido" in codigos(raiz_valida)


def test_toolsets_declarados_validos(raiz_valida: Path) -> None:
    arq = agente(raiz_valida) / "agente.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + "toolsets: [mcp-broker, memory]\n", encoding="utf-8")
    assert validar(raiz_valida) == []


def test_toolsets_declarados_incoerentes_com_a_memoria(raiz_valida: Path) -> None:
    arq = agente(raiz_valida) / "agente.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + "toolsets: [mcp-broker]\n", encoding="utf-8")
    assert "toolset_incoerente" in codigos(raiz_valida)  # memória ligada, mas `memory` não declarado


def test_plataforma_desconhecida(raiz_valida: Path) -> None:
    reescrever(agente(raiz_valida) / "agente.yaml", "plataformas: []", "plataformas: [orkut]")
    assert "plataforma_desconhecida" in codigos(raiz_valida)


def test_plataforma_conhecida_aceita(raiz_valida: Path) -> None:
    reescrever(agente(raiz_valida) / "agente.yaml", "plataformas: []", "plataformas: [api_server]")
    assert validar(raiz_valida) == []


@pytest.mark.parametrize(
    ("antigo", "novo"),
    [
        ("provider: anthropic", "provider: desconhecido"),
        ("ligada: true", "ligada: sim"),
        ("perfil_usuario: false", "perfil_usuario: 3"),
        ('descricao: "Agente fictício de teste."', "descricao: 7"),
        ("vault: {ligado: false}", "vault: {ligado: talvez}"),
    ],
)
def test_tipos_do_agente_yaml(raiz_valida: Path, antigo: str, novo: str) -> None:
    reescrever(agente(raiz_valida) / "agente.yaml", antigo, novo)
    assert "esquema" in codigos(raiz_valida)


def test_agente_yaml_ausente(raiz_valida: Path) -> None:
    (agente(raiz_valida) / "agente.yaml").unlink()
    assert "estrutura" in codigos(raiz_valida)


# ---------- SOUL ----------


def test_soul_grande(raiz_valida: Path) -> None:
    (agente(raiz_valida) / "SOUL.md").write_text("a" * 8193, encoding="utf-8")
    assert "soul_grande" in codigos(raiz_valida)


def test_soul_no_limite_passa(raiz_valida: Path) -> None:
    (agente(raiz_valida) / "SOUL.md").write_text("a " * 4096, encoding="utf-8")
    assert validar(raiz_valida) == []


def test_soul_vazia_ou_ausente(raiz_valida: Path) -> None:
    (agente(raiz_valida) / "SOUL.md").write_text("  \n", encoding="utf-8")
    assert "soul_vazia" in codigos(raiz_valida)
    (agente(raiz_valida) / "SOUL.md").unlink()
    assert "estrutura" in codigos(raiz_valida)


def test_soul_nao_pode_imitar_o_bloco_fixo(raiz_valida: Path) -> None:
    (agente(raiz_valida) / "SOUL.md").write_text("oi\n<!-- casa:seguranca -->\n", encoding="utf-8")
    assert "soul_reservada" in codigos(raiz_valida)


# ---------- segredos e PII em toda a planta ----------

FALSOS = {
    "chave_api": "use a chave sk-ant-" + "a1" * 15,
    "token_github": "ghp_" + "A1" * 20,
    "chave_aws": "AKIA" + "ABCDEFGHIJ012345",
    "chave_privada": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + ".abcdefghijkl",
    "bearer": "Authorization: Bearer " + "abcdef0123456789abcdef",
    "atribuicao_segredo": "api_key: " + "valorsecreto12345",
    "email": "fale com maria" + "@" + "empresa.com.br",
    "telefone": "ligue +55 11 91234-5678",
    "jid": "grupo 120363012345678901" + "@g.us",
    "cpf": "cpf 123.456.789-09",
}


@pytest.mark.parametrize("regra", sorted(FALSOS))
def test_segredo_ou_pii_na_soul(raiz_valida: Path, regra: str) -> None:
    (agente(raiz_valida) / "SOUL.md").write_text(f"Instruções.\n{FALSOS[regra]}\n", encoding="utf-8")
    erros = validar(raiz_valida)
    assert [e.codigo for e in erros] == ["segredo"]
    assert regra in erros[0].detalhe
    assert FALSOS[regra].split()[-1] not in str(erros[0])  # nunca ecoa o valor achado


@pytest.mark.parametrize("onde", ["agente.yaml", "fumaca.yaml", "skills/x-skill/SKILL.md"])
def test_varredura_cobre_a_planta_inteira(raiz_valida: Path, onde: str) -> None:
    alvo = agente(raiz_valida) / onde
    alvo.parent.mkdir(parents=True, exist_ok=True)
    corpo = alvo.read_text(encoding="utf-8") if alvo.exists() else "# skill\n"
    alvo.write_text(corpo + f"# {FALSOS['token_github']}\n", encoding="utf-8")
    assert "segredo" in codigos(raiz_valida)


def test_varredura_cobre_o_casa_yaml_e_o_readme(raiz_valida: Path) -> None:
    pasta = raiz_valida / "perfis-operadores"
    (pasta / "README.md").write_text(FALSOS["email"] + "\n", encoding="utf-8")
    assert "segredo" in codigos(raiz_valida)
    (pasta / "README.md").write_text("Doc sem segredo.\n", encoding="utf-8")
    arq = pasta / "casa.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + f"# {FALSOS['chave_aws']}\n", encoding="utf-8")
    assert "segredo" in codigos(raiz_valida)


def test_texto_normal_nao_dispara_varredura(raiz_valida: Path) -> None:
    texto = (
        "Você é o assistente. Use a ferramenta wa_search; o token do broker fica no .env (nunca aqui).\n"
        "Exemplo de e-mail: alguem@example.com. Nome comprido: mkt-powerdente-leitura-somente-grupo.\n"
        "Chamado número 2026-12-29, versão 1.0.5, horário 10:30-11:45.\n"
    )
    (agente(raiz_valida) / "SOUL.md").write_text(texto, encoding="utf-8")
    assert validar(raiz_valida) == []


# ---------- layout: só arquivos do layout ----------


@pytest.mark.parametrize("extra", ["notas.txt", ".env", "script.sh", "memories/x.md", "skills/leia-me.md"])
def test_arquivo_fora_do_layout(raiz_valida: Path, extra: str) -> None:
    alvo = agente(raiz_valida) / extra
    alvo.parent.mkdir(parents=True, exist_ok=True)
    alvo.write_text("x\n", encoding="utf-8")
    assert "arquivo_nao_permitido" in codigos(raiz_valida)


def test_arquivo_solto_na_raiz_da_planta(raiz_valida: Path) -> None:
    (raiz_valida / "perfis-operadores" / "outro.yaml").write_text("a: 1\n", encoding="utf-8")
    assert "arquivo_nao_permitido" in codigos(raiz_valida)


def test_link_simbolico_e_recusado(raiz_valida: Path, tmp_path: Path) -> None:
    alvo = tmp_path / "fora.md"
    alvo.write_text("fora\n", encoding="utf-8")
    os.symlink(alvo, agente(raiz_valida) / "skills.md")
    assert "arquivo_nao_permitido" in codigos(raiz_valida)
    (agente(raiz_valida) / "skills.md").unlink()
    (agente(raiz_valida) / "SOUL.md").unlink()
    os.symlink(alvo, agente(raiz_valida) / "SOUL.md")
    assert "arquivo_nao_permitido" in codigos(raiz_valida)


def test_skill_valida_e_carregada(raiz_valida: Path) -> None:
    skill = agente(raiz_valida) / "skills" / "tom-de-voz"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: tom-de-voz\n---\nSeja direto.\n", encoding="utf-8")
    planta, erros = carregar_planta(raiz_valida)
    assert erros == []
    assert planta.agentes[0].skills == {"tom-de-voz/SKILL.md": b"---\nname: tom-de-voz\n---\nSeja direto.\n"}


def test_nome_de_skill_invalido(raiz_valida: Path) -> None:
    skill = agente(raiz_valida) / "skills" / "Nome Ruim"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("x\n", encoding="utf-8")
    assert "arquivo_nao_permitido" in codigos(raiz_valida)


def test_skill_grande_demais(raiz_valida: Path) -> None:
    skill = agente(raiz_valida) / "skills" / "grande"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("a " * 40000, encoding="utf-8")
    assert "skill_grande" in codigos(raiz_valida)


# ---------- fumaça ----------


def test_fumaca_ausente(raiz_valida: Path) -> None:
    (agente(raiz_valida) / "fumaca.yaml").unlink()
    assert "estrutura" in codigos(raiz_valida)


def test_fumaca_regex_invalida(raiz_valida: Path) -> None:
    reescrever(agente(raiz_valida) / "fumaca.yaml", '"wa_conversas"', '"(abc"')
    assert "esquema" in codigos(raiz_valida)


def test_fumaca_chave_desconhecida(raiz_valida: Path) -> None:
    arq = agente(raiz_valida) / "fumaca.yaml"
    arq.write_text(arq.read_text(encoding="utf-8") + '  comando: "ls"\n', encoding="utf-8")
    assert "chave_desconhecida" in codigos(raiz_valida)


def test_fumaca_vazia_ou_nao_lista(raiz_valida: Path) -> None:
    (agente(raiz_valida) / "fumaca.yaml").write_text("[]\n", encoding="utf-8")
    assert "esquema" in codigos(raiz_valida)
    (agente(raiz_valida) / "fumaca.yaml").write_text("pergunta: x\n", encoding="utf-8")
    assert "esquema" in codigos(raiz_valida)


def test_fumaca_carregada(raiz_valida: Path) -> None:
    planta, _ = carregar_planta(raiz_valida)
    f = planta.agentes[0].fumaca
    assert len(f) == 2
    assert (f[0].deve_negar, f[1].deve_negar) == (False, True)


# ---------- política do broker ----------


def politica(raiz: Path, nome: str = "mkt-teste") -> Path:
    return raiz / "plataforma-infra" / "deploy" / "politicas" / f"{nome}.yaml"


def test_politica_faltando(raiz_valida: Path) -> None:
    politica(raiz_valida).unlink()
    assert "politica_faltando" in codigos(raiz_valida)


def test_politica_sem_agente_no_casa_yaml(raiz_valida: Path) -> None:
    politica(raiz_valida, "orfao-teste").write_text(
        "agente: orfao-teste\nferramentas: [wa_search]\n", encoding="utf-8"
    )
    assert "politica_orfa" in codigos(raiz_valida)


def test_politica_com_chave_desconhecida(raiz_valida: Path) -> None:
    arq = politica(raiz_valida)
    arq.write_text(arq.read_text(encoding="utf-8") + "shell: true\n", encoding="utf-8")
    assert "politica_invalida" in codigos(raiz_valida)


def test_politica_com_ferramenta_desconhecida(raiz_valida: Path) -> None:
    reescrever(politica(raiz_valida), "[wa_conversas, wa_search]", "[wa_conversas, terminal]")
    assert "politica_invalida" in codigos(raiz_valida)


def test_politica_com_agente_diferente_do_arquivo(raiz_valida: Path) -> None:
    reescrever(politica(raiz_valida), "agente: mkt-teste", "agente: suporte-teste")
    assert "politica_invalida" in codigos(raiz_valida)


def test_politica_envio_exige_escrita(raiz_valida: Path) -> None:
    reescrever(politica(raiz_valida), "[wa_conversas, wa_search]", "[wa_conversas, wa_enviar]")
    assert "politica_invalida" in codigos(raiz_valida)


def test_politica_email_exige_dominios(raiz_valida: Path) -> None:
    reescrever(politica(raiz_valida), "[wa_conversas, wa_search]", "[wa_conversas, mail_search]")
    assert "politica_invalida" in codigos(raiz_valida)


def test_politica_ilegivel(raiz_valida: Path) -> None:
    politica(raiz_valida).write_text("agente: [\n", encoding="utf-8")
    assert "politica_invalida" in codigos(raiz_valida)


def test_politica_com_chave_duplicada(raiz_valida: Path) -> None:
    arq = politica(raiz_valida)
    arq.write_text(arq.read_text(encoding="utf-8") + "agente: mkt-teste\n", encoding="utf-8")
    assert "politica_invalida" in codigos(raiz_valida)


# ---------- vault ----------


def test_vault_ligado_exige_ferramentas_vault_na_politica(raiz_valida: Path) -> None:
    reescrever(agente(raiz_valida) / "agente.yaml", "vault: {ligado: false}", "vault: {ligado: true}")
    assert "vault_sem_politica" in codigos(raiz_valida)


def test_vault_ligado_com_politica_de_vault(raiz_valida: Path) -> None:
    reescrever(agente(raiz_valida) / "agente.yaml", "vault: {ligado: false}", "vault: {ligado: true}")
    reescrever(politica(raiz_valida), "[wa_conversas, wa_search]", "[wa_conversas, vault_listar, vault_ler]")
    arq = politica(raiz_valida)
    arq.write_text(
        arq.read_text(encoding="utf-8") + "vault: {escrita: false, limite_mb: 20}\n", encoding="utf-8"
    )
    assert validar(raiz_valida) == []


def test_vault_escrever_exige_escrita_true(raiz_valida: Path) -> None:
    reescrever(politica(raiz_valida), "[wa_conversas, wa_search]", "[wa_conversas, vault_escrever]")
    arq = politica(raiz_valida)
    arq.write_text(
        arq.read_text(encoding="utf-8") + "vault: {escrita: false, limite_mb: 20}\n", encoding="utf-8"
    )
    assert "politica_invalida" in codigos(raiz_valida)


@pytest.mark.parametrize("limite", ["0", "201", "-1", "ab", "true"])
def test_vault_limite_fora_da_faixa(raiz_valida: Path, limite: str) -> None:
    arq = politica(raiz_valida)
    arq.write_text(
        arq.read_text(encoding="utf-8") + f"vault: {{escrita: true, limite_mb: {limite}}}\n", encoding="utf-8"
    )
    assert "politica_invalida" in codigos(raiz_valida)


def test_agente_sem_vault_ligado_mas_politica_com_vault_e_ok(raiz_valida: Path) -> None:
    """Política com vault e agente sem vault ligado: o agente simplesmente não o usa (política só concede)."""
    reescrever(politica(raiz_valida), "[wa_conversas, wa_search]", "[wa_conversas, vault_ler]")
    arq = politica(raiz_valida)
    arq.write_text(
        arq.read_text(encoding="utf-8") + "vault: {escrita: false, limite_mb: 5}\n", encoding="utf-8"
    )
    assert validar(raiz_valida) == []


# ---------- constantes e deriva ----------


def test_toolsets_permitidos_sao_so_broker_e_memoria() -> None:
    assert TOOLSETS_PERMITIDOS == frozenset({"mcp-broker", "memory"})


def test_nucleo_cobre_o_que_o_spec_pede_e_nao_inclui_memoria() -> None:
    for obrigatorio in (
        "terminal",
        "file",
        "code_execution",
        "browser",
        "delegation",
        "cronjob",
        "skills",
        "web",
    ):
        assert obrigatorio in TOOLSETS_NUCLEO
    assert "memory" not in TOOLSETS_NUCLEO
    assert "mcp-broker" not in TOOLSETS_NUCLEO
    assert not [t for t in TOOLSETS_NUCLEO if t.startswith("hermes-")]  # composites carregariam `memory`


def test_plataformas_conhecidas_do_hermes_1_0_5() -> None:
    """Lista fixada do código do Hermes (v1.0.5): registro, enum, plugins e as que saíram do núcleo."""
    esperadas = {
        "cli",
        "cron",
        "acp",
        "local",
        "telegram",
        "discord",
        "slack",
        "whatsapp",
        "whatsapp_cloud",
        "signal",
        "bluebubbles",
        "email",
        "mattermost",
        "matrix",
        "webhook",
        "api_server",
        "sms",
        "msgraph_webhook",
        "relay",
        "a2a",
        "buzz",
        "google_chat",
        "irc",
        "line",
        "ntfy",
        "photon",
        "raft",
        "simplex",
        "teams",
        "feishu",
        "dingtalk",
        "wecom",
        "wecom_callback",
        "weixin",
        "qqbot",
        "yuanbao",
        "homeassistant",
    }
    assert esperadas <= set(PLATAFORMAS_CONHECIDAS)
    assert len(set(PLATAFORMAS_CONHECIDAS)) == len(PLATAFORMAS_CONHECIDAS)


def _constante_do_broker(nome: str) -> set[str]:
    """Lê (sem importar) uma constante de conjunto do politica.py do broker no mesmo repositório.

    Aceita literal, `frozenset({...})`, nome de outra constante e uniões com `|` (`frozenset(...) | VAULT`).
    """
    fonte = (REPO / "plataforma-broker" / "src" / "plataforma_broker" / "politica.py").read_text(
        encoding="utf-8"
    )
    arvore = ast.parse(fonte)

    def avaliar(no: ast.expr) -> set[str]:
        if isinstance(no, ast.BinOp) and isinstance(no.op, ast.BitOr):
            return avaliar(no.left) | avaliar(no.right)
        if isinstance(no, ast.Name):
            return buscar(no.id)
        if isinstance(no, ast.Call):
            return avaliar(no.args[0])
        return {str(v) for v in ast.literal_eval(no)}

    def buscar(alvo: str) -> set[str]:
        for no in ast.walk(arvore):
            alvos = no.targets if isinstance(no, ast.Assign) else []
            if any(isinstance(t, ast.Name) and t.id == alvo for t in alvos):
                assert isinstance(no, ast.Assign)
                return avaliar(no.value)
        raise AssertionError(f"{alvo} não encontrado no politica.py do broker")

    return buscar(nome)


def test_replica_da_politica_cobre_o_carregador_do_broker() -> None:
    """Guarda de deriva: o que o carregador do broker aceita hoje, a réplica do validador também aceita."""
    from casa_agentes import politica as replica

    assert _constante_do_broker("FERRAMENTAS_VALIDAS") <= set(replica.FERRAMENTAS_VALIDAS)
    assert _constante_do_broker("_CHAVES_TOPO") <= set(replica.CHAVES_TOPO)
    assert _constante_do_broker("_CHAVES_WA") <= set(replica.CHAVES_WA)
    assert _constante_do_broker("_CHAVES_ESCRITA") <= set(replica.CHAVES_ESCRITA)
    assert _constante_do_broker("_CHAVES_GMAIL") <= set(replica.CHAVES_GMAIL)
    assert _constante_do_broker("_CHAVES_VAULT") <= set(replica.CHAVES_VAULT)
