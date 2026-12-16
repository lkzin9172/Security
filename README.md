# 🛡️ SECURITY PRO

Bot Discord de proteção, configuração de canais, respostas automáticas de saudação e atendimento Gemini em tickets.

## O que foi corrigido nesta atualização
- Corrigido o erro `overwrites parameter expects a dict`: a criação dos canais sempre recebe um mapa válido de permissões.
- A configuração automática cria/atualiza `security-pro-logs` (privado) e `avisos-oficiais` (somente leitura para membros).
- O painel `/security` agora permite escolher manualmente o canal de logs e o canal de avisos, além do cargo responsável.
- Mensagens simples como `oi`, `olá`, `opa` e `bom dia` recebem resposta automática.
- O atendimento Gemini usa o contexto recente do ticket e registra detalhes técnicos no log do Railway quando a API falha.
- O banco SQLite antigo é migrado automaticamente sem apagar configurações e advertências existentes.

## Requisitos
- Python 3.11+
- Intents **Server Members Intent** e **Message Content Intent** habilitadas no Discord Developer Portal.
- Permissões do bot: View Channels, Send Messages, Read Message History, Manage Messages, Moderate Members, Kick Members, Ban Members, Manage Channels e Use Application Commands.
- O cargo do bot deve ficar acima dos cargos que ele precisa moderar.

## Variáveis do Railway
Configure em **Variables**:
- `DISCORD_TOKEN` = token do bot Discord
- `GEMINI_API_KEY` = chave da API Gemini
- `GEMINI_MODEL` = `gemini-2.5-flash`
- `DB_PATH` = `/data/guardian.sqlite3` (com Volume montado em `/data`)

Start Command: `python bot.py`

## Atualização
Substitua o `bot.py` pelo arquivo desta versão e faça redeploy. O `requirements.txt`, `.env.example` e `.gitignore` não precisam ser alterados. Se estiver usando o ZIP completo, extraia todos os arquivos e atualize o repositório.

## Como configurar no Discord
1. Execute `/security` como dono do servidor.
2. Selecione o cargo responsável.
3. Selecione o canal de logs e o canal de avisos, ou clique em **Configuração automática**.
4. Ative **Administrar** e **Atendimento IA** para habilitar as respostas Gemini em tickets e threads.

## Observações importantes
- No canal `avisos-oficiais`, membros comuns não podem enviar mensagens; equipe com permissão de administrador e o cargo responsável podem publicar.
- Saudações curtas são respondidas em canais comuns. O Gemini responde em canais com `ticket`, `suporte`, `atendimento` ou `pedido` no nome, e em threads, quando os dois modos estão ligados.
- Para a IA funcionar, a chave `GEMINI_API_KEY` precisa ser válida e a API Gemini deve estar habilitada no Google AI Studio.
- O bot não consegue interceptar slash commands executados por outros aplicativos.
- O sistema de advertências aplica 1 hora de timeout na primeira e segunda infrações e banimento na terceira, desde que o bot tenha permissões e posição de cargo adequadas.
- Mantenha um administrador humano de confiança e teste as permissões em um servidor de teste antes de usar em produção.


## Atualização de moderação e Gemini

- Configure `GEMINI_MODEL=gemini-3.5-flash-lite` no Railway. O modelo antigo `gemini-2.5-flash` foi retirado para projetos novos em dezembro de 2026.
- No painel `/security`, ligue **Administrar** e **Atendimento IA**. O Gemini responde em canais com nome contendo `ticket`, `suporte`, `atendimento` ou `pedido`, e em threads.
- Use o botão **Testar Gemini** no painel para verificar a chave e o modelo. O detalhe do erro HTTP aparece nos logs do Railway.
- A 1ª e a 2ª advertências aplicam timeout de 6 horas; a 3ª tenta banir. O contador fica limitado a `3/3`.
- Para timeout, o bot precisa da permissão **Moderar membros**. Para a 3ª advertência, precisa de **Banir membros**. O cargo do bot deve ficar acima dos cargos dos membros que ele moderará. O Discord não permite que um bot puna membros com cargo igual ou superior ao dele, nem mesmo com código.
- Para apagar mensagens no canal de avisos, o bot precisa de **Gerenciar mensagens**. Para configuração automática, precisa de **Gerenciar canais**.
- No Discord Developer Portal, ative os intents privilegiados **Server Members Intent** e **Message Content Intent**.
