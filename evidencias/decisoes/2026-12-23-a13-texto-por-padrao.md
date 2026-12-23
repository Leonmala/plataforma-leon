# A1.3 (resposta em voz) - DECISAO-LEON

Data: 2026-12-23. Canal: WhatsApp (áudio do Leon, transcrito pelo Whisper local).
Fala do Leon: "Em geral, você deve sempre me responder em texto, você deve responder em áudio só quando eu solicitar
e enviar áudio para meus contatos sempre que eu te solicitar."

Decisão: o critério A1.3 do spec (`/voice on` / resposta automática em áudio) deixa de valer. Resposta padrão em texto;
áudio só sob pedido. Aplicado: voice.auto_tts=false no perfil marina.
O que foi provado: a geração de voz pt-BR (Edge TTS, pt-BR-FranciscaNeural) funciona no servidor e gera .ogg de voz
(teste fora do gateway, 7,5 s). Não foi verificado o envio de áudio pelo gateway no WhatsApp.
Pendência para o agente operador (não é da Marina): enviar áudio ao Leon e aos contatos dele quando ele pedir.
Confirmado pelo Leon: "Sim, pode e deve" (registrar o passo 1a como concluído).
