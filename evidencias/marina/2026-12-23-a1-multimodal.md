# Fase 1, 1a (multimodal): evidência observada pela Marina (ACEITO-MARINA)

Data: 2026-12-23. Perfil: marina (o self-chat do Leon é roteado para ele). Decisão D8: Whisper local no servidor.
Relatório completo (fora do repo, no container da Marina): /workspace/spikes/multimodal/relatorio.md.

## Config aplicada (backup antes da mudança em plans/backups/marina-config.yaml.2026-12-23-antes-multimodal)
- stt.provider=local, stt.local.model=small, stt.language=pt
- tts.provider=edge, tts.edge.voice=pt-BR-FranciscaNeural
- voice.auto_tts=false (decisão do Leon: resposta sempre em texto; ver decisoes/2026-12-23-a13-texto-por-padrao.md)
- Dependências: `hermes pm install --extra edge-tts --extra stt-whisper` (ambiente novo no volume persistente,
  registrado em installs/<id>/facts.json). Gateway reiniciado pelo Leon com `/restart` às 18:07 UTC;
  o processo novo carregou o ambiente novo (mapeamentos do venv novo em /proc/<pid>/maps).

## A1.1: transcrição (5/5 sem erro)
O Leon gravou 5 frases livres em vez das roteirizadas (critério: todas as palavras da frase). As 5 transcrições
saíram idênticas ao que ele falou, inclusive nomes próprios e datas. (O conteúdo das frases não vai para o repo público.)
Teste prévio fora do gateway (áudio sintético de ~10 s): único erro "Leon" -> "Leão".

## A1.2: imagens (2/2)
1. Foto de um cardápio impresso em espanhol: texto lido e resumido corretamente (alergênicos, imposto de 8%, preços dinâmicos).
2. Foto da tela do Gmail: remetente, horário e os 4 itens numerados do e-mail lidos corretamente.

## A1.4: recursos, sem queda
- Processo do gateway: mesmo PID do reinício (18:06 UTC) até a verificação às 22:21 UTC, sem novo "Starting Hermes
  Gateway" no log => sem queda durante os 6 áudios e 2 imagens.
- RAM do gateway: ~550 MB antes dos áudios; pico (VmHWM) 1,34 GB; 0,98 GB depois (modelo carregado). VPS: 16 GB, 4 CPUs.
- CPU: a amostragem a cada 2 s (18:22-19:07) terminou antes dos áudios chegarem (22:17), então o pico de CPU por áudio
  vem do teste fora do gateway: 5,4 s para ~10 s de áudio (32 s no 1º uso, carregando o modelo).
