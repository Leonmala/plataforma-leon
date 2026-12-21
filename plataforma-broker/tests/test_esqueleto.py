from plataforma_broker import __version__


def test_pacote_importa_com_versao() -> None:
    assert __version__ == "0.0.0"
