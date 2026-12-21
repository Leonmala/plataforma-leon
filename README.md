# plataforma-leon

Plataforma de agentes do Leon: broker de acesso, arquivador de WhatsApp, aprovações e integração Google.
Construída pela Marina (agente desenvolvedora). Plano e specs: perfil `marina`, pasta `plans/`.

## Pastas
- `plataforma-broker/`: broker (MCP + políticas + adaptadores) e verificador (aprovações + TOTP). Python 3.12.
- `wa-dispositivos/`: arquivador, mensageiro e midia-worker (WhatsApp/Baileys). Node 20.
- `plataforma-infra/`: compose, redes, egress, scripts de verificação no host e os portões (`portoes/`).
- `perfis-operadores/`: configuração dos agentes operadores (2º Hermes).
- `evidencias/`: registro de aceites (`aceites.csv`) e saídas de cada run.

## Como o código entra no `main` (portões G1–G11)
1. Cada tarefa vira uma branch `fase-<N>/<tarefa>` e um pull request.
2. O CI (`.github/workflows/ci.yml`) confere a fase liberada, a integridade dos portões, roda a regressão completa
   e a contagem mínima de testes. Vermelho = o merge fica bloqueado.
3. Só o Leon muda as variáveis `FASE_LIBERADA`, `HASH_PORTOES` e `MIN_TESTES` e a proteção do `main`.

Rodar a regressão na bancada: `make check`. Ver se uma fase pode começar: `make fase N=1`.
