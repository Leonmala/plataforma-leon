# Evidência gerada no container da Marina (estado ACEITO-MARINA) - DECISAO-LEON

Data: 2026-12-23. Canal: WhatsApp (self-chat roteado para a Marina). Resposta do Leon: "aceito ambos, pode trabalhar".

Pergunta 2 feita ao Leon (mesma mensagem da pergunta sobre o A0.7; texto em /workspace/fase-0-pendencias.md):
"Fatos do container da Marina (A0.1, A0.3, A0.13 parte B, A0.14, A0.17): o portão só aceita link do CI ou prova do
host. Recomendação: aceitar o arquivo com a saída real gerada pela Marina, marcado como tal."

Decisão: aceito. Esses aceites valem com o arquivo de saída real gerado pela Marina, guardado em evidencias/marina/ e
marcado no aceites.csv com o estado ACEITO-MARINA (nunca VERIFIED). Implementado no portao-fase.sh pelo PR #19.
Limite: vale para fatos que o CI e o host não conseguem observar (dentro do container da Marina). O resto continua
exigindo link do CI ou evidencias/host/.
