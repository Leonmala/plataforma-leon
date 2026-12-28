# A1.5 e A1.7 + liberação das fases 2 e 3 (MVP do arquivo do WhatsApp) - DECISAO-LEON

Data: 2026-12-28. Canal: WhatsApp.

Contexto mostrado ao Leon: o sistema (broker + arquivador) não existe ainda; o spike 1b (24 h, 1 conversa) e o
spike 1d (chip) estavam pendentes; a R1 proíbe dado real sem a central isolada.

Falas do Leon:
- "antes do chip vamos resolver o arquivador"
- "quero tudo que vier do meu whats ... o que quero mais que o teste é que ja tenhamos o sistema e o banco montado"
- "ok, podemos fazer como voce sugere, esquece 2 dias, seu plano tem que ser executado em 1 dia maximo. use
  multagentes" (proposta aceita: versão enxuta do broker e do arquivador, só leitura, só texto).

Decisões:
- A1.5 (spike 1b): substituído pela construção direta do arquivador enxuto. Os números que o spike mediria
  (mensagens/dia, histórico no pareamento, estabilidade do bridge, LID x número) passam a ser medidos no sistema real.
- A1.7 (spike 1d, chip): ADIADO, não feito. Reabrir antes da fase 4 (canal e aprovações); a fase 4 não começa sem ele.
- Fases 2 e 3 liberadas em escopo enxuto: plans/specs/fase-2-3-mvp-wa.md (Marina). O resto das fases 2 e 3
  continua valendo e volta depois.
- Mídia: só texto. Histórico entregue no pareamento: gravar.
Risco aceito: começar a gravar sem o spike de 24 h; o isolamento (R1) continua obrigatório.
