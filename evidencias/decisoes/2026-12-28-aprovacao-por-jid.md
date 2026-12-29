# Fase 4 (envio): aprovação pelo JID do Leon, sem código autenticador - DECISAO-LEON

Data: 2026-12-28. Canal: WhatsApp. Fonte: o próprio Leon. Decisão dele, não aceite da Marina: por isso o estado é
DECISAO-LEON (e não ACEITO-MARINA). Esta decisão NÃO altera `evidencias/aceites.csv`.

## Pergunta
O envio de WhatsApp e e-mail por agentes precisa de aprovação humana. A aprovação deve exigir um código de
autenticador (TOTP, o D13 da fase 4) ou basta o Leon responder do próprio WhatsApp (o JID dele)?

## Decisão do Leon (literal)
- "nao quero codigo de autenticacao...meu JID faz este papel".
- Sobre o chip: "ainda nao tenho chip...vamos construindo tudo que nao depende do chip".

## O que ficou decidido
1. Sem TOTP. Aprova quem responde no grupo de aprovações com o JID do Leon (número ou LID), **citando a prévia
   atual** (a mensagem que o verificador postou) com "ok", "sim" ou "aprovo", ou com "não"/"cancela" para cancelar
   (mensagem encaminhada não vale). O D13 fica substituído nesta parte.
2. Construir agora tudo que não depende do chip: broker (pendentes e `/interno`), verificador e mensageiro. O
   mensageiro tem `profiles: [chip]` no compose e só sobe quando houver chip (`deploy/envio.sh --chip`). Sem o
   chip, o verificador também fica aguardando (`GRUPO_APROVACOES`/`CHIP_JIDS` no .env) e nada é enviado.
3. O pareamento do mensageiro e o teste real ficam para quando o chip chegar.

## Risco aceito pelo Leon
- O JID prova o **número**, não a **pessoa**. Qualquer aparelho ligado ao número do Leon pode aprovar, inclusive a
  ponte do self-chat da Marina (que fala como ele). Um código de autenticador exigiria algo que esse aparelho não
  tem; o JID não exige.
- Mitigação parcial (não elimina o risco): só vale citando a prévia **atual**; a prévia vale 3 minutos; cada
  `msg_id` só é aceito uma vez; o hash do conteúdo é conferido no broker (conteúdo mudou = 409, nada é enviado);
  o grupo de aprovações só pode ter o Leon e o chip (qualquer outro participante cancela tudo e pausa o
  verificador); limites de 3 pendentes abertas por agente e 20 envios por hora; pendente expira em 24 h; kill
  switch `python -m plataforma_broker trava on|off`.

## Como reabrir
Voltar ao TOTP do D13: o verificador passa a exigir o código junto com a citação (a semente fica no volume do
verificador, que já existe no compose sem saída para a internet). Basta o Leon dizer; nenhuma outra peça muda.
