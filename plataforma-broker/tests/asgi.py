"""Cliente ASGI mínimo para testar apps Starlette sem rede (sem depender do httpx)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

Resposta = tuple[int, dict[str, str], bytes]


async def chamar(
    app: Any,
    metodo: str,
    caminho: str,
    *,
    headers: Mapping[str, str] | None = None,
    corpo: bytes | Iterable[bytes] = b"",
    content_length: bool = True,
    query: str = "",
) -> Resposta:
    """Faz uma requisição HTTP direto no app ASGI. `corpo` pode ser um iterável de pedaços."""
    pedacos = [corpo] if isinstance(corpo, bytes) else list(corpo)
    total = sum(len(p) for p in pedacos)
    cab = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if content_length and total:
        cab.append((b"content-length", str(total).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": metodo,
        "scheme": "http",
        "path": caminho,
        "raw_path": caminho.encode(),
        "query_string": query.encode(),
        "headers": cab,
        "client": ("127.0.0.1", 50000),
        "server": ("broker", 8701),
    }
    fila = [*pedacos] or [b""]
    estado: dict[str, Any] = {"i": 0, "status": 0, "headers": {}, "corpo": b""}

    async def receive() -> dict[str, Any]:
        i = estado["i"]
        if i < len(fila):
            estado["i"] = i + 1
            return {"type": "http.request", "body": fila[i], "more_body": i + 1 < len(fila)}
        return {"type": "http.disconnect"}

    async def send(msg: dict[str, Any]) -> None:
        if msg["type"] == "http.response.start":
            estado["status"] = msg["status"]
            estado["headers"] = {k.decode().lower(): v.decode() for k, v in msg["headers"]}
        elif msg["type"] == "http.response.body":
            estado["corpo"] += msg.get("body", b"")

    await app(scope, receive, send)
    return int(estado["status"]), dict(estado["headers"]), bytes(estado["corpo"])
