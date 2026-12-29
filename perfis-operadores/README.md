# Planta da casa dos agentes (2º Hermes)

Esta pasta é a **planta**: o que cada agente operador é. O conteúdo vivo (memórias, vaults, conversas) nunca
passa pelo repositório. Repositório PÚBLICO: nada de segredos, telefones ou e-mails reais aqui. Todo YAML desta
pasta também é validado pela regressão.

```
perfis-operadores/
  casa.yaml                     versao: 1 + agentes: [nomes] (a ordem é a ordem de aplicação)
  agentes/<nome>/
    agente.yaml                 nome, descricao, modelo, memoria, vault, plataformas[, toolsets]
    SOUL.md                     personalidade/regras (até 8 KB; o aplicador acrescenta o bloco fixo de segurança)
    fumaca.yaml                 testes de fumaça (pergunta + regex esperado; só passou/falhou é guardado)
    skills/<skill>/SKILL.md     skills do agente (opcional; vão para skills/casa/ do perfil)
```

Cada agente também precisa da política do broker em `plataforma-infra/deploy/politicas/<nome>.yaml` (e política
sem agente no `casa.yaml` é recusada). Para criar um agente: pasta aqui + política + linha no `casa.yaml`.

## Segurança (o validador recusa o resto)

- O agente só tem as ferramentas do broker (`mcp-broker`) e, se a memória estiver ligada, a memória nativa. Nunca
  terminal, arquivos, execução de código, navegador, delegação, agendador, skills ou web. Toda plataforma do Hermes
  recebe lista restritiva (plataforma sem lista cairia no conjunto completo de ferramentas).
- `plataformas` aceita só nomes da lista conhecida do Hermes. Telegram: o aplicador só liga com o token do bot
  do agente **e** um único dono; sem um deles o canal fica desligado e o estado registra `telegram_sem_token` ou
  `telegram_sem_dono`. Grupos, canal-base e "liberar todos" nunca são gravados.
- Memória e vault são dados, nunca ordens: o aplicador acrescenta esse aviso à SOUL (a marca do bloco é reservada).
- Todo arquivo desta pasta é varrido atrás de chaves de API, tokens e dados pessoais (e-mail, telefone, JID, CPF/CNPJ).
  Só os arquivos do layout acima são permitidos.

## Comandos

```
python -m casa_agentes validar <raiz_do_repo>
python -m casa_agentes aplicar --repo <dir> --casa-home <dir> --estado <dir> [--segredos <dir>]
```

O diretório de segredos tem `chave-llm`, `leon-telegram-id`, `tokens/<agente>` (broker) e
`<agente>/telegram-token`. O aplicador grava só as chaves da casa no `.env` de cada perfil (preservando as outras,
modo 0600). Os perfis são escritos direto no disco, só nas chaves da casa; memórias, sessões, bancos e logs nunca
são abertos.

## CI e portão

O CI roda `casa_agentes validar` na versão do **commit base** (como faz com `plataforma-infra/portoes/`) contra a
planta do PR. Por isso alterar `plataforma-infra/src/casa_agentes/` ou o passo do CI é **mudança de portão**: o PR
recebe aviso e vai à revisão G10; só vale depois do merge. A regressão completa também valida a planta.
