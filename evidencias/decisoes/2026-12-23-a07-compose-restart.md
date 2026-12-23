# A0.7 "containers sobrevivem a restart do Docker" - DECISAO-LEON (risco aceito)

Data: 2026-12-23. Canal: WhatsApp (self-chat roteado para a Marina). Resposta do Leon: "aceito ambos, pode trabalhar".

Pergunta feita: o teste no host (evidencias/host/fase-0-20261223T015955Z.txt) só fez `compose restart` (A0.7 = PARCIAL
pelo critério do verificar/fase-0.sh). Aceitar assim, como risco aceito, ou marcar uma janela para o reinício completo
do Docker (derruba Hermes e WhatsApp por alguns minutos)?

Decisão: aceito com `compose restart`. Sem janela de reinício completo do Docker.
(A mesma resposta aceitou a pergunta 2, sobre evidência do container da Marina: ver 2026-12-23-evidencia-container-marina.md.)
Risco aceito: um reinício do daemon Docker (ex.: atualização do host) ainda não foi observado; se algum container não
voltar sozinho, o sintoma aparece como WhatsApp/Hermes fora do ar até o Leon reiniciar pelo painel.
Reabrir: o verificar/fase-0.sh tem REINICIAR_DOCKER=1 para quando houver uma janela.
