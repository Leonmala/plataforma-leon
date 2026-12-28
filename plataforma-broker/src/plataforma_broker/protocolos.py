"""Interface mínima do armazém que os servidores usam (o armazém real vive em armazem.py).

Os servidores só dependem deste Protocol: testes injetam um fake e o `serve` injeta o `Armazem` real.
Os parâmetros são `Any` de propósito: o contrato de tipos fino é do armazém, não dos servidores.
"""

from __future__ import annotations

from typing import Any, Protocol


class ArmazemLike(Protocol):
    ultimos_avisos: list[str]

    def aplicar_eventos(self, eventos: Any) -> tuple[int, int]: ...

    def exclusoes(self) -> dict[str, list[str]]: ...

    def adicionar_exclusao(self, jid: str) -> None: ...

    def resolver_conversas(
        self,
        conversas: Any,
        grupos_com_privados: Any,
        grupos_com_privados_por_nome: Any,
    ) -> set[str]: ...

    def conversas(self, permitidos: Any) -> list[dict[str, Any]]: ...

    def buscar(
        self,
        q: str,
        permitidos: Any,
        chat: Any = None,
        desde: Any = None,
        ate: Any = None,
        limite: Any = 20,
    ) -> list[dict[str, Any]]: ...

    def thread(
        self,
        chat: str,
        permitidos: Any,
        ate: Any = None,
        limite: Any = 50,
    ) -> list[dict[str, Any]]: ...

    def esquecer_conversa(self, jid: str, /) -> dict[str, Any]: ...

    def esquecer_pessoa(self, numero_ou_lid: str, /) -> dict[str, Any]: ...

    def fechar(self) -> None: ...
