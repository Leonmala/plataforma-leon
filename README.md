# plataforma-leon

Plataforma de agentes do Leon: broker de acesso, arquivador de WhatsApp, aprovações e integração Google.
Construída pela Marina (agente desenvolvedora). Plano e specs: perfil `marina`, pasta `plans/`.

## Pastas
- `plataforma-broker/`: broker (MCP + políticas + adaptadores) e verificador (aprovações + TOTP). Python 3.12.
- `wa-dispositivos/`: arquivador, mensageiro e midia-worker (WhatsApp/Baileys). Node 20.
- `plataforma-infra/`: compose, redes, egress, scripts de verificação no host e os portões (`portoes/`).
- `perfis-operadores/`: configuração dos agentes operadores (2º Hermes).
- `evidencias/`: registro de aceites (`aceites.csv`) e saídas de cada run.

## Como o código entra no `main`
1. Cada tarefa vira uma branch `fase-<N>/<tarefa>` e um pull request.
2. O CI (`.github/workflows/ci.yml`) roda a regressão completa. Vermelho = o merge fica bloqueado
   (ruleset `protege-main`: sem push direto, PR obrigatório, check `portao` obrigatório).
3. A liberação de fase é dada pelo Leon no chat e registrada no relatório da fase.

Rodar a regressão na bancada: `make check`. Ver se uma fase pode começar: `make fase N=1`.
