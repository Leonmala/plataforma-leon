# A1.6 (spike OAuth, projeto gws-pessoal-leon) - DECISAO-LEON

Data: 2026-12-28. Canal: WhatsApp. Fonte: o próprio Leon olhando o Google Cloud Console (a Marina não tem acesso ao
console; por isso o estado é DECISAO-LEON, não ACEITO-MARINA). Nenhum dado do Google foi lido.

## Status de publicação
- Antes: TESTE, com o próprio Leon como único usuário de teste. Nesse modo o refresh token expira em 7 dias.
- Recomendação da Marina: publicar (uso pessoal, sem verificação; aceitar o aviso "app não verificado" no login).
- Leon: "ok...app publicada". Status agora: EM PRODUÇÃO (relatado pelo Leon, não conferido pela Marina).

## Escopos
- Leon: "o scopo é total, habilitei tudo". Leon: "mantem tudo...depois de ver funcionando eu gerencio limitacoes".
- Risco aceito pelo Leon: diverge do plano (revisão S1: OAuth do Leon só Gmail + Agenda; Drive/Docs/Planilhas por
  credencial separada por agente). Um token vazado abriria tudo. Reavaliar na fase 6, antes do primeiro login real.

## Prazo do refresh token
- Não existe token Google no servidor hoje (busca por arquivos de token em HERMES_HOME e /opt/data, 2026-12-28).
  O login real acontece na fase 6 (broker). Com o app em produção, o token não expira em 7 dias; continua sujeito a
  revogação pelo Leon, troca de senha ou 6 meses sem uso. O monitor de renovação fica na fase 6.
