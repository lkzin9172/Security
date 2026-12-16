# 🛡️ Discord Guardian

Bot de proteção e atendimento para Discord, com painel `/security config`, logs privados,
canal de aviso protegido, detecção de termos comuns de raid, timeout progressivo e integração opcional Gemini.

## Requisitos
- Python 3.11+
- Bot criado no Discord Developer Portal
- Intents **Server Members Intent** e **Message Content Intent** habilitadas no portal
- Permissões: View Channels, Send Messages, Read Message History, Manage Messages,
  Moderate Members, Kick Members, Ban Members, Manage Channels e Use Application Commands.
- O cargo do bot deve ficar acima dos cargos que ele precisa moderar.

## Instalação local
1. `python -m venv .venv`
2. Ative o ambiente virtual.
3. `pip install -r requirements.txt`
4. Copie `.env.example` para `.env` e preencha os tokens.
5. `python bot.py`
6. No Discord, o dono executa `/security config`.

## Railway
- Crie um projeto e conecte o repositório GitHub.
- Configure as variáveis `DISCORD_TOKEN` e `GEMINI_API_KEY` em Variables.
- Use `python bot.py` como Start Command.
- Adicione um Volume persistente e defina `DB_PATH=/data/guardian.sqlite3` para preservar configurações e strikes.
- Não envie `.env`, tokens ou chaves para o GitHub.

## Importante: limites e segurança
- Não existe execução em zero milissegundos: o Discord entrega o evento e o bot reage depois.
- Mensagens em canais só podem ser apagadas depois que o evento chega ao bot.
- Bots recém-adicionados são expulsos por padrão. Adicione IDs confiáveis à tabela `trusted_bots` antes de convidar bots legítimos.
- O detector de contas recentes apenas registra sinais; idade da conta não prova roubo.
- Timeout do Discord tem limite de 28 dias. Este projeto usa 1 hora, 1 hora e banimento na terceira infração do canal protegido.
- O detector de palavras é uma camada básica, não intercepta slash commands de outros aplicativos nem impede comandos executados por bots externos.
- A IA não recebe histórico completo de tickets nem dados privados de clientes; o contexto inicial inclui nomes de cargos/canais e a mensagem atual. Revise a política de privacidade antes de usar em produção.
- Teste primeiro em um servidor de teste. Conceda apenas as permissões necessárias e mantenha um administrador humano de confiança.
