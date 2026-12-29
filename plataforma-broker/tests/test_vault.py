"""Armazenamento do vault: caminhos, limites, links simbólicos, isolamento entre agentes e exportação."""

from __future__ import annotations

import io
import os
import stat
import tarfile
from pathlib import Path

import pytest

from plataforma_broker import vault as modulo_vault
from plataforma_broker.vault import MAX_ARQUIVO, ErroVault, Vault

MB = 1024 * 1024


@pytest.fixture
def v(tmp_path: Path) -> Vault:
    return Vault(tmp_path / "vault")


def _codigo(e: pytest.ExceptionInfo[ErroVault]) -> str:
    return e.value.codigo


# --- leitura e escrita -----------------------------------------------------------------------------------
def test_escrever_e_ler(v: Vault) -> None:
    tamanho, total = v.escrever("a", "notas/ideias.md", "olá, mundo\n".encode(), "substituir", MB)
    assert tamanho == total == len("olá, mundo\n".encode())
    assert v.ler("a", "notas/ideias.md") == "olá, mundo\n".encode()


def test_substituir_troca_e_anexar_acrescenta(v: Vault) -> None:
    v.escrever("a", "x.md", b"um\n", "substituir", MB)
    v.escrever("a", "x.md", b"dois\n", "anexar", MB)
    assert v.ler("a", "x.md") == b"um\ndois\n"
    tamanho, total = v.escrever("a", "x.md", b"novo", "substituir", MB)
    assert (tamanho, total) == (4, 4)
    assert v.ler("a", "x.md") == b"novo"


def test_anexar_cria_o_arquivo_quando_nao_existe(v: Vault) -> None:
    v.escrever("a", "p/q/r.md", b"oi", "anexar", MB)
    assert v.ler("a", "p/q/r.md") == b"oi"


def test_ler_inexistente(v: Vault, tmp_path: Path) -> None:
    with pytest.raises(ErroVault) as e:
        v.ler("a", "nao-tem.md")
    assert _codigo(e) == "nao_encontrado"
    v.escrever("a", "x.md", b"1", "substituir", MB)
    with pytest.raises(ErroVault) as e2:
        v.ler("a", "pasta/nao-tem.md")
    assert _codigo(e2) == "nao_encontrado"


def test_modos_de_arquivo_sao_restritos_e_nao_sobram_temporarios(v: Vault, tmp_path: Path) -> None:
    v.escrever("a", "n/x.md", b"1", "substituir", MB)
    v.escrever("a", "n/x.md", b"2", "substituir", MB)
    base = tmp_path / "vault" / "a"
    assert stat.S_IMODE((base / "n" / "x.md").stat().st_mode) == 0o600
    assert stat.S_IMODE((base / "n").stat().st_mode) == 0o700
    assert stat.S_IMODE(base.stat().st_mode) == 0o700
    assert sorted(p.name for p in (base / "n").iterdir()) == ["x.md"]


# --- caminhos ---------------------------------------------------------------------------------------------
CAMINHOS_RUINS = [
    "../x.md",
    "a/../x.md",
    "a/../../x.md",
    "/etc/x.md",
    "/x.md",
    "./x.md",
    "a//b.md",
    "a/b/",
    "A.md",
    "Notas/x.md",
    "nota.txt",
    "nota",
    "nota.MD",
    "nota.md.md",
    "x.md/",
    "a b.md",
    "a\\b.md",
    "a/b/c/d/e.md",  # profundidade 5
    ".md",
    "a/.md",
    ".oculto.md",
    "~/x.md",
    "x.md\n",
    "x\x00.md",
    "a\u2215b.md",  # barra de divisão
    "a\u2044b.md",  # barra de fração
    "a\uff0fb.md",  # barra de largura total
    "\uff41.md",  # 'a' de largura total
    "caf\u00e9.md",
    "x" * 200 + ".md",
    "",
    " ",
]


@pytest.mark.parametrize("caminho", CAMINHOS_RUINS)
def test_caminho_fora_do_padrao_e_recusado_em_todas_as_operacoes(
    v: Vault, tmp_path: Path, caminho: str
) -> None:
    with pytest.raises(ErroVault) as e1:
        v.escrever("a", caminho, b"x", "substituir", MB)
    assert _codigo(e1) == "parametro_invalido"
    with pytest.raises(ErroVault) as e2:
        v.ler("a", caminho)
    assert _codigo(e2) == "parametro_invalido"
    assert not (tmp_path / "vault").exists() or list((tmp_path / "vault").rglob("*.md")) == []
    assert not (tmp_path / "x.md").exists() and not (tmp_path / "etc").exists()


@pytest.mark.parametrize("caminho", [None, 5, b"x.md", ["x.md"]])
def test_caminho_que_nao_e_texto_e_recusado(v: Vault, caminho: object) -> None:
    with pytest.raises(ErroVault) as e:
        v.ler("a", caminho)  # type: ignore[arg-type]
    assert _codigo(e) == "parametro_invalido"


@pytest.mark.parametrize("caminho", ["a.md", "a-b_c9.md", "a/b.md", "a/b/c.md", "a/b/c/d.md"])
def test_caminhos_validos_incluindo_profundidade_4(v: Vault, caminho: str) -> None:
    v.escrever("a", caminho, b"ok", "substituir", MB)
    assert v.ler("a", caminho) == b"ok"


def test_caminho_de_200_caracteres_e_o_maximo(v: Vault) -> None:
    ok = "a/" + "x" * (200 - len("a/") - len(".md")) + ".md"
    assert len(ok) == 200
    # o nome de arquivo do sistema aceita até 255 bytes por componente
    v.escrever("a", ok, b"ok", "substituir", MB)
    with pytest.raises(ErroVault):
        v.ler("a", "a/" + "x" * (201 - len("a/") - len(".md")) + ".md")


# --- limites ----------------------------------------------------------------------------------------------
def test_arquivo_de_256_kb_cabe_e_um_byte_a_mais_nao(v: Vault) -> None:
    v.escrever("a", "g.md", b"x" * MAX_ARQUIVO, "substituir", 10 * MB)
    with pytest.raises(ErroVault) as e:
        v.escrever("a", "h.md", b"x" * (MAX_ARQUIVO + 1), "substituir", 10 * MB)
    assert _codigo(e) == "limite_excedido"
    assert not (v.existe("a") and "h.md" in [x.caminho for x in v.listar("a")])


def test_anexar_que_passa_de_256_kb_e_recusado_e_o_arquivo_fica_intacto(v: Vault) -> None:
    v.escrever("a", "g.md", b"x" * (MAX_ARQUIVO - 10), "substituir", 10 * MB)
    with pytest.raises(ErroVault) as e:
        v.escrever("a", "g.md", b"y" * 11, "anexar", 10 * MB)
    assert _codigo(e) == "limite_excedido"
    assert v.ler("a", "g.md") == b"x" * (MAX_ARQUIVO - 10)
    v.escrever("a", "g.md", b"y" * 10, "anexar", 10 * MB)
    assert len(v.ler("a", "g.md")) == MAX_ARQUIVO


def test_total_respeita_o_limite_e_substituir_conta_so_a_diferenca(v: Vault) -> None:
    limite = 300_000
    v.escrever("a", "um.md", b"x" * 200_000, "substituir", limite)
    with pytest.raises(ErroVault) as e:
        v.escrever("a", "dois.md", b"x" * 100_001, "substituir", limite)
    assert _codigo(e) == "limite_excedido"
    assert [x.caminho for x in v.listar("a")] == ["um.md"]
    v.escrever("a", "dois.md", b"x" * 100_000, "substituir", limite)  # bate exatamente no limite
    v.escrever("a", "um.md", b"x" * 150_000, "substituir", limite)  # encolher sempre cabe
    v.escrever("a", "tres.md", b"x" * 50_000, "substituir", limite)  # e libera espaço
    with pytest.raises(ErroVault):
        v.escrever("a", "tres.md", b"x" * 50_001, "anexar", limite)


def test_limite_e_por_agente(v: Vault) -> None:
    v.escrever("a", "x.md", b"x" * 1000, "substituir", 1000)
    v.escrever("b", "x.md", b"x" * 1000, "substituir", 1000)  # a pasta cheia de A não afeta B


def test_no_maximo_2000_arquivos(v: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(modulo_vault, "MAX_ARQUIVOS", 3)
    for i in range(3):
        v.escrever("a", f"n{i}.md", b"1", "substituir", MB)
    with pytest.raises(ErroVault) as e:
        v.escrever("a", "n3.md", b"1", "substituir", MB)
    assert _codigo(e) == "limite_excedido"
    v.escrever("a", "n0.md", b"2", "substituir", MB)  # trocar um existente continua valendo


def test_texto_vazio_e_modo_invalido(v: Vault) -> None:
    with pytest.raises(ErroVault) as e:
        v.escrever("a", "x.md", b"", "substituir", MB)
    assert _codigo(e) == "parametro_invalido"
    with pytest.raises(ErroVault) as e2:
        v.escrever("a", "x.md", b"1", "apagar", MB)
    assert _codigo(e2) == "parametro_invalido"


# --- links simbólicos e tipos de arquivo ------------------------------------------------------------------
def _fora(tmp_path: Path) -> Path:
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "segredo.md").write_bytes(b"SEGREDO-FORA")
    return fora


def test_link_simbolico_de_arquivo_nao_e_seguido(v: Vault, tmp_path: Path) -> None:
    fora = _fora(tmp_path)
    v.escrever("a", "ok.md", b"1", "substituir", MB)
    base = tmp_path / "vault" / "a"
    os.symlink(fora / "segredo.md", base / "link.md")
    with pytest.raises(ErroVault) as e:
        v.ler("a", "link.md")
    assert _codigo(e) == "negado"
    for modo in ("substituir", "anexar"):
        with pytest.raises(ErroVault) as e2:
            v.escrever("a", "link.md", b"PLANTADO", modo, MB)
        assert _codigo(e2) == "negado"
    assert (fora / "segredo.md").read_bytes() == b"SEGREDO-FORA"
    assert os.path.islink(base / "link.md")
    assert [x.caminho for x in v.listar("a")] == ["ok.md"]  # o link nem aparece


def test_link_simbolico_de_pasta_no_meio_do_caminho_nao_e_seguido(v: Vault, tmp_path: Path) -> None:
    fora = _fora(tmp_path)
    v.escrever("a", "ok.md", b"1", "substituir", MB)
    os.symlink(fora, tmp_path / "vault" / "a" / "notas")
    with pytest.raises(ErroVault) as e:
        v.ler("a", "notas/segredo.md")
    assert _codigo(e) == "negado"
    with pytest.raises(ErroVault) as e2:
        v.escrever("a", "notas/novo.md", b"PLANTADO", "substituir", MB)
    assert _codigo(e2) == "negado"
    assert sorted(p.name for p in fora.iterdir()) == ["segredo.md"]
    assert [x.caminho for x in v.listar("a")] == ["ok.md"]


def test_pasta_do_agente_que_virou_link_e_negada(v: Vault, tmp_path: Path) -> None:
    fora = _fora(tmp_path)
    (tmp_path / "vault").mkdir()
    os.symlink(fora, tmp_path / "vault" / "a")
    with pytest.raises(ErroVault) as e:
        v.ler("a", "segredo.md")
    assert _codigo(e) == "negado"
    with pytest.raises(ErroVault) as e2:
        v.escrever("a", "novo.md", b"PLANTADO", "substituir", MB)
    assert _codigo(e2) == "negado"
    with pytest.raises(ErroVault):
        v.listar("a")
    assert sorted(p.name for p in fora.iterdir()) == ["segredo.md"]


def test_link_duro_para_arquivo_de_fora_nao_e_lido(v: Vault, tmp_path: Path) -> None:
    fora = _fora(tmp_path)
    v.escrever("a", "ok.md", b"1", "substituir", MB)
    os.link(fora / "segredo.md", tmp_path / "vault" / "a" / "duro.md")
    with pytest.raises(ErroVault) as e:
        v.ler("a", "duro.md")
    assert _codigo(e) == "negado"
    with pytest.raises(ErroVault):
        v.escrever("a", "duro.md", b"PLANTADO", "substituir", MB)
    assert (fora / "segredo.md").read_bytes() == b"SEGREDO-FORA"


def test_fifo_com_nome_de_nota_nao_trava_nem_e_lido(v: Vault, tmp_path: Path) -> None:
    v.escrever("a", "ok.md", b"1", "substituir", MB)
    os.mkfifo(tmp_path / "vault" / "a" / "fifo.md")
    with pytest.raises(ErroVault) as e:
        v.ler("a", "fifo.md")
    assert _codigo(e) == "negado"
    assert [x.caminho for x in v.listar("a")] == ["ok.md"]


def test_pasta_com_nome_de_nota_e_negada(v: Vault, tmp_path: Path) -> None:
    v.escrever("a", "ok.md", b"1", "substituir", MB)
    (tmp_path / "vault" / "a" / "dir.md").mkdir()
    with pytest.raises(ErroVault) as e:
        v.ler("a", "dir.md")
    assert _codigo(e) == "negado"
    with pytest.raises(ErroVault):
        v.escrever("a", "dir.md", b"x", "substituir", MB)


# --- isolamento entre agentes -----------------------------------------------------------------------------
def test_um_agente_nunca_enxerga_o_vault_de_outro(v: Vault) -> None:
    v.escrever("a", "segredo.md", b"SEGREDO-DE-A", "substituir", MB)
    v.escrever("b", "meu.md", b"de b", "substituir", MB)
    with pytest.raises(ErroVault) as e:
        v.ler("b", "segredo.md")
    assert _codigo(e) == "nao_encontrado"
    assert [x.caminho for x in v.listar("b")] == ["meu.md"]
    assert v.listar("c") == []
    assert v.ler("a", "segredo.md") == b"SEGREDO-DE-A"


@pytest.mark.parametrize("agente", ["../b", "a/../b", "A", "", "a/b", "/abs", ".", "..", "a b", "x" * 65])
def test_nome_de_agente_malicioso_e_recusado(v: Vault, agente: str) -> None:
    for operacao in (
        lambda: v.ler(agente, "x.md"),
        lambda: v.escrever(agente, "x.md", b"1", "substituir", MB),
        lambda: v.listar(agente),
    ):
        with pytest.raises(ErroVault) as e:
            operacao()
        assert _codigo(e) == "parametro_invalido"


# --- listagem ---------------------------------------------------------------------------------------------
def test_listar_em_ordem_e_com_prefixo(v: Vault) -> None:
    for caminho in ("b.md", "notas/z.md", "notas/a.md", "notas/sub/c.md", "outras/d.md"):
        v.escrever("a", caminho, b"1", "substituir", MB)
    assert [x.caminho for x in v.listar("a")] == [
        "b.md",
        "notas/a.md",
        "notas/sub/c.md",
        "notas/z.md",
        "outras/d.md",
    ]
    assert [x.caminho for x in v.listar("a", "notas")] == ["notas/a.md", "notas/sub/c.md", "notas/z.md"]
    assert [x.caminho for x in v.listar("a", "notas/")] == ["notas/a.md", "notas/sub/c.md", "notas/z.md"]
    assert v.listar("a", "nada") == []
    for ruim in ("../b", "/abs", "Notas", "a/b/c/d", "a.md"):
        with pytest.raises(ErroVault):
            v.listar("a", ruim)


def test_listar_ignora_arquivos_fora_do_padrao_e_temporarios(v: Vault, tmp_path: Path) -> None:
    v.escrever("a", "ok.md", b"1", "substituir", MB)
    base = tmp_path / "vault" / "a"
    (base / "lixo.txt").write_bytes(b"x")
    (base / ".tmp-abc").write_bytes(b"x")
    (base / "Maiuscula.md").write_bytes(b"x")
    assert [x.caminho for x in v.listar("a")] == ["ok.md"]


def test_listar_devolve_tamanho(v: Vault) -> None:
    v.escrever("a", "x.md", "ação".encode(), "substituir", MB)
    [entrada] = v.listar("a")
    assert entrada.bytes == len("ação".encode()) and entrada.modificado > 1_000_000_000


# --- exportação ---------------------------------------------------------------------------------------------
def _ler_tar(bruto: bytes) -> dict[str, bytes]:
    conteudo: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(bruto), mode="r:") as tar:
        for membro in tar.getmembers():
            assert membro.isfile()  # nada de links nem pastas no backup
            arquivo = tar.extractfile(membro)
            assert arquivo is not None
            conteudo[membro.name] = arquivo.read()
    return conteudo


def test_exportar_gera_tar_so_do_agente(v: Vault, tmp_path: Path) -> None:
    v.escrever("a", "um.md", b"UM", "substituir", MB)
    v.escrever("a", "p/dois.md", b"DOIS", "substituir", MB)
    v.escrever("b", "alheio.md", b"ALHEIO", "substituir", MB)
    os.symlink(tmp_path, tmp_path / "vault" / "a" / "link.md")
    saida = io.BytesIO()
    assert v.exportar("a", saida) == 2
    assert _ler_tar(saida.getvalue()) == {"a/um.md": b"UM", "a/p/dois.md": b"DOIS"}


def test_existe_distingue_agente_com_e_sem_vault(v: Vault) -> None:
    v.escrever("a", "x.md", b"1", "substituir", MB)
    assert v.existe("a") and not v.existe("zzz")
