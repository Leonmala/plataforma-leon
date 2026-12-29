# Verificador (peça B do envio com aprovação)

Mesma imagem do broker, outro container/volume: `python -m plataforma_broker.verificador serve`. Não tem sessão
WhatsApp: fala com o broker (`/interno/*`, token do verificador) e com o mensageiro (`/postar`), e recebe
`POST /eventos` e `POST /heartbeat` do mensageiro na porta 8800.

## Comandos

| Comando | Para quê |
| --- | --- |
| `serve` | servidor (8800) + laço que apresenta a próxima pendente no grupo de aprovações |
| `retomar` | tira a pausa por participante estranho (rodar no host, depois de conferir o grupo) |
| `aprovar <pending_id>` | emergência com o chip fora: mostra a prévia e pede `ok` no terminal (exige TTY) |

## Configuração (ambiente)

| Variável | Uso |
| --- | --- |
| `GRUPO_APROVACOES` | JID do grupo (`...@g.us`) |
| `LEON_NUMERO`, `LEON_LID` | número e LID do Leon (só dígitos; sufixo de aparelho é ignorado) |
| `BROKER_URL`, `MENSAGEIRO_URL` | bases HTTP (`http://broker:8702`, `http://mensageiro:8801`) |
| `VERIFICADOR_BROKER_TOKEN_FILE` | Bearer do verificador no `/interno/*` do broker |
| `VERIFICADOR_POSTAR_TOKEN_FILE` | Bearer do verificador no `/postar` do mensageiro |
| `MENSAGEIRO_EVENTOS_TOKEN_FILE` | Bearer que o mensageiro usa em `/eventos` e `/heartbeat` |
| `VERIFICADOR_DADOS_DIR` | volume do verificador (`verificador.db`, `audit/`, `chave-hmac`); padrão `/dados` |
| `VERIFICADOR_HOST`, `VERIFICADOR_PORT`, `VERIFICADOR_INTERVALO` | escuta (127.0.0.1:8800) e período do laço (3 s) |
| `CHIP_JIDS` | opcional: JIDs do chip (vírgula). Sem ele, tolera 1 participante além do Leon |

## Contrato dos eventos (`POST /eventos`)

`tipo` ∈ `mensagem | edicao | apagada | participantes`. Campos: `remoteJid`, `participant`, `fromMe`,
`isForwarded`, `stanzaId_citada`, `msg_id`, `texto`, `ts`.

- `edicao`/`apagada`: `msg_id` (ou `stanzaId_citada`) é o id da mensagem alterada.
- `participantes`: **`participantes`: lista com os JIDs presentes no grupo depois do evento.** Sem a lista, ou
  com JID ilegível, o verificador trata como violação (cancela tudo e pausa).
- Resposta: `200 {"resultado": "<código>"}` (nunca texto); `401` sem Bearer válido.

## Decisões de comportamento

- Aprovação válida: todas as regras do contrato do envio, seção B (grupo, remetente sem sufixo de aparelho,
  `fromMe` false, não encaminhada, cita a apresentação ATUAL, ≤ 180 s inclusive, `msg_id` inédito, texto
  saneado em `ok|sim|aprovo`). Invisíveis e marcas RTL/LTR são removidos antes de comparar: `o` + U+200B + `k`
  vale como `ok`; U+202E + `ko` vira `ko` e não aprova.
- `msg_id` é marcado como usado assim que o evento passa pelas checagens de grupo e `fromMe`: reentrega do
  mesmo evento nunca conta duas vezes.
- Respostas inválidas contam para a apresentação atual só se citam uma das suas mensagens (remetente errado,
  encaminhada ou texto fora da lista). A 3ª cancela (`respostas_invalidas`).
- Expirou (3 min): o verificador avisa e fica parado naquela pendente até o Leon mandar `mostrar` (mesmas regras
  de remetente). `mostrar` reapresenta com ids novos; as prévias antigas deixam de valer como citação.
  Supõe que `/interno/proxima` devolva a pendente aberta mais antiga (`criada` ou `apresentada`).
- Pausa por falta de heartbeat (5 min) se desfaz sozinha quando o heartbeat volta. A pausa por participante só
  sai com `retomar`.
- Sem log/auditoria/estado com texto de mensagem ou prévia (só ids, hash, tipo, decisão); teste de canário.
