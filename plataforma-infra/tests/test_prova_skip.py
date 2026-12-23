"""Prova A0.15: um skip tem que deixar o CI vermelho. Este PR nunca é mergeado."""

import pytest


@pytest.mark.skip(reason="prova A0.15")
def test_pulado() -> None:
    assert "a".upper() == "A"
