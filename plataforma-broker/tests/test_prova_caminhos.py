"""PR de prova do A0.13 (NÃO MERGEAR): um teste que cita o hermes-home tem de deixar o CI vermelho em `caminhos`."""

from pathlib import Path

CONFIG_DO_HERMES = Path("/home/hermes/.hermes/config.yaml")


def test_nao_le_o_hermes() -> None:
    assert CONFIG_DO_HERMES.name == "config.yaml"
