import os, re, json, time, asyncio, logging, sqlite3
from datetime import timedelta
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
DB_PATH = os.getenv("DB_PATH", "guardian.sqlite3")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("guardian")

# Detection is intentionally conservative. Customize this list for your server.
RAID_TERMS = re.compile(
    r"(?i)(?:^|\\s)(?:\\?nuke|/nuke|!nuke|\\.nuke|\\?raid|/raid|!raid|"
    r"massban|masskick|deleteroles|deletechannels|server.?nuke)(?:\\s|$)"
)
MAX_TIMEOUT_DAYS = 28
STRIKE_TIMEOUT_SECONDS = 60 * 60

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS config(
            guild_id INTEGER PRIMARY KEY, owner_role_id INTEGER, log_channel_id INTEGER,
            guard_channel_id INTEGER, admin_mode INTEGER DEFAULT 0, auto_setup INTEGER DEFAULT 0,
            ai_enabled INTEGER DEFAULT 0, ticket_category_id INTEGER)""")
        con.execute("""CREATE TABLE IF NOT EXISTS strikes(
            guild_id INTEGER, user_id INTEGER, count INTEGER, updated REAL,
            PRIMARY KEY(guild_id,user_id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS trusted_bots(
            guild_id INTEGER, user_id INTEGER, PRIMARY KEY(guild_id,user_id))""")

def get_config(guild_id):
    with db() as con:
        row = con.execute("SELECT * FROM config WHERE guild_id=?", (guild_id,)).fetchone()
        return dict(row) if row else {}

def set_config(guild_id, **values):
    allowed = {"owner_role_id","log_channel_id","guard_channel_id","admin_mode",
               "auto_setup","ai_enabled","ticket_category_id"}
    values = {k:v for k,v in values.items() if k in allowed}
    if not values: return
    with db() as con:
        con.execute("INSERT OR IGNORE INTO config(guild_id) VALUES(?)", (guild_id,))
        for key, value in values.items():
            con.execute(f"UPDATE config SET {key}=? WHERE guild_id=?", (value, guild_id))

def is_owner(member: discord.Member) -> bool:
    cfg = get_config(member.guild.id)
    role_id = cfg.get("owner_role_id")
    return member.id == member.guild.owner_id or bool(role_id and any(r.id == role_id for r in member.roles))

async def log_event(guild, message: str):
    cfg = get_config(guild.id)
    channel = guild.get_channel(cfg.get("log_channel_id") or 0)
    if channel:
        try:
            await channel.send(message[:1900], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.exception("Could not send audit log")

async def ensure_channel(guild, name, topic=None, private=False):
    existing = discord.utils.get(guild.text_channels, name=name)
    if existing: return existing
    overwrites = None
    if private:
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        }
        for role in guild.roles:
            if role.permissions.administrator:
                overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
    return await guild.create_text_channel(name, topic=topic, overwrites=overwrites, reason="Discord Guardian setup")

async def auto_setup(guild):
    me = guild.me
    if not me.guild_permissions.manage_channels:
        raise PermissionError("Preciso da permissão Gerenciar Canais.")
    logs = await ensure_channel(guild, "guardian-logs", "🔒 Logs privados do sistema de segurança.", private=True)
    guard = await ensure_channel(guild, "📢・leia-antes-de-falar",
        "Canal de aviso de segurança. Mensagens de membros são removidas.", private=False)
    set_config(guild.id, log_channel_id=logs.id, guard_channel_id=guard.id, auto_setup=1)
    try:
        await guard.send(
            "🛡️ **CENTRAL DE PROTEÇÃO DA ORGANIZAÇÃO**\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ **Não envie mensagens nem comandos neste canal.**\n"
            "Este espaço protege o servidor contra contas comprometidas e tentativas de RAID.\n"
            "Mensagens de membros serão removidas e poderão gerar punições.\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "🔐 A equipe de segurança monitora este espaço."
        )
    except discord.HTTPException:
        pass
    return logs, guard

async def punish(guild, member, reason, timeout_seconds=None, ban=False):
    if member.id == guild.owner_id or member.guild_permissions.administrator:
        await log_event(guild, f"⚠️ Ação automática ignorada para {member.mention}: conta com privilégios administrativos. Motivo: {reason}")
        return
    me = guild.me
    if member.top_role >= me.top_role:
        await log_event(guild, f"⚠️ Não consegui moderar {member.mention}: cargo acima/igual ao meu.")
        return
    try:
        if ban:
            await member.ban(reason=reason, delete_message_seconds=0)
            await log_event(guild, f"⛔ **BANIMENTO**: {member} (`{member.id}`) — {reason}")
        elif timeout_seconds:
            await member.timeout(timedelta(seconds=min(timeout_seconds, MAX_TIMEOUT_DAYS*86400)), reason=reason)
            await log_event(guild, f"🔇 **TIMEOUT**: {member} (`{member.id}`) — {reason}")
        else:
            await member.kick(reason=reason)
            await log_event(guild, f"🚪 **EXPULSÃO**: {member} (`{member.id}`) — {reason}")
    except discord.Forbidden:
        await log_event(guild, f"❌ Falha ao moderar {member.mention}: permissões/cargo insuficientes.")
    except discord.HTTPException as e:
        await log_event(guild, f"❌ Falha na moderação de {member.mention}: {e}")

async def apply_strike(member, reason):
    with db() as con:
        row = con.execute("SELECT count FROM strikes WHERE guild_id=? AND user_id=?",
                          (member.guild.id, member.id)).fetchone()
        count = (row["count"] if row else 0) + 1
        con.execute("""INSERT INTO strikes(guild_id,user_id,count,updated) VALUES(?,?,?,?)
            ON CONFLICT(guild_id,user_id) DO UPDATE SET count=excluded.count,updated=excluded.updated""",
            (member.guild.id, member.id, count, time.time()))
    if count == 1:
        await punish(member.guild, member, f"1ª advertência: {reason}", timeout_seconds=STRIKE_TIMEOUT_SECONDS)
        action = "1 hora de timeout"
    elif count == 2:
        await punish(member.guild, member, f"2ª advertência: {reason}", timeout_seconds=STRIKE_TIMEOUT_SECONDS)
        action = "1 hora de timeout"
    else:
        await punish(member.guild, member, f"3ª advertência: {reason}", ban=True)
        action = "banimento"
    try:
        await member.send(f"🛡️ **Discord Guardian**\n⚠️ Infração registrada: **{count}/3**.\n📌 Motivo: {reason}\n🔨 Medida aplicada: **{action}**.")
    except discord.HTTPException:
        pass
    await log_event(member.guild, f"📋 {member.mention}: **{count}/3 chances** — {reason} — {action}")

async def gemini_reply(prompt: str, context: str) -> Optional[str]:
    if not GEMINI_API_KEY:
        return "🤖 A assistência por IA ainda não está configurada. A equipe foi avisada."
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = {"system_instruction":{"parts":[{"text":
        "Você é o atendente oficial deste servidor Discord. Responda em português brasileiro, "
        "com educação, clareza e emojis moderados. Use somente as informações de contexto fornecidas. "
        "Nunca invente preços, estoque, regras, links ou promessas. Se faltar informação, diga que vai encaminhar à equipe."
    }]}, "contents":[{"parts":[{"text":f"Contexto do servidor:\n{context}\n\nMensagem do membro:\n{prompt}"}]}],
        "generationConfig":{"temperature":0.35,"maxOutputTokens":500}}
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(url, json=payload) as resp:
            data = await resp.json()
            if resp.status != 200:
                log.warning("Gemini API error: %s", data)
                return "⚠️ Não consegui consultar a IA agora. Um atendente humano poderá ajudar."
            try:
                return data["candidates"][0]["content"]["parts"][0]["text"][:1900]
            except (KeyError, IndexError, TypeError):
                return "⚠️ Não consegui formular uma resposta agora."

def is_ticket_context(channel):
    if isinstance(channel, discord.Thread):
        return True
    if isinstance(channel, discord.TextChannel):
        name = channel.name.lower()
        return any(x in name for x in ("ticket", "suporte", "atendimento", "pedido"))
    return False

class RolePicker(discord.ui.RoleSelect):
    def __init__(self, guild_id):
        super().__init__(placeholder="Selecione o cargo de dono/responsável", min_values=1, max_values=1)
        self.guild_id = guild_id
    async def callback(self, interaction):
        set_config(self.guild_id, owner_role_id=self.values[0].id)
        await interaction.response.send_message(f"✅ Cargo responsável definido: {self.values[0].mention}", ephemeral=True)

class SecurityPanel(discord.ui.View):
    def __init__(self, guild):
        super().__init__(timeout=180)
        self.guild = guild
        self.refresh_labels()
        self.add_item(RolePicker(guild.id))
    def refresh_labels(self):
        cfg = get_config(self.guild.id)
        self.admin_mode = bool(cfg.get("admin_mode"))
        self.ai_mode = bool(cfg.get("ai_enabled"))
    async def interaction_check(self, interaction):
        if not isinstance(interaction.user, discord.Member) or not is_owner(interaction.user):
            await interaction.response.send_message("⛔ Somente o responsável configurado pode usar este painel.", ephemeral=True)
            return False
        return True
    @discord.ui.button(label="Configuração automática", emoji="⚙️", style=discord.ButtonStyle.primary, row=1)
    async def setup(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            logs, guard = await auto_setup(self.guild)
            await interaction.followup.send(f"✅ Configurado!\n📋 Logs: {logs.mention}\n🛡️ Canal protegido: {guard.mention}", ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"❌ Não foi possível configurar: {e}", ephemeral=True)
    @discord.ui.button(label="Administrar: DESLIGADO", emoji="🔴", style=discord.ButtonStyle.danger, row=2)
    async def admin_toggle(self, interaction, button):
        new = not bool(get_config(self.guild.id).get("admin_mode"))
        set_config(self.guild.id, admin_mode=int(new))
        button.label = "Administrar: LIGADO" if new else "Administrar: DESLIGADO"
        button.emoji = "🟢" if new else "🔴"
        button.style = discord.ButtonStyle.success if new else discord.ButtonStyle.danger
        await interaction.response.edit_message(view=self)
    @discord.ui.button(label="Atendimento IA: DESLIGADO", emoji="🤖", style=discord.ButtonStyle.secondary, row=2)
    async def ai_toggle(self, interaction, button):
        new = not bool(get_config(self.guild.id).get("ai_enabled"))
        set_config(self.guild.id, ai_enabled=int(new))
        button.label = "Atendimento IA: LIGADO" if new else "Atendimento IA: DESLIGADO"
        button.emoji = "🟢" if new else "🔴"
        button.style = discord.ButtonStyle.success if new else discord.ButtonStyle.secondary
        await interaction.response.edit_message(view=self)

class Guardian(commands.Bot):
    async def setup_hook(self):
        init_db()
        await self.tree.sync()

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True
bot = Guardian(command_prefix="!", intents=intents)

@bot.event
async def on_ready():
    log.info("Logged in as %s (%s)", bot.user, bot.user.id)

@bot.tree.command(name="security", description="Abre o painel privado de segurança")
@app_commands.describe(config="Use config para abrir a configuração")
async def security(interaction: discord.Interaction, config: str = "config"):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await interaction.response.send_message("Use este comando dentro de um servidor.", ephemeral=True)
    cfg = get_config(interaction.guild.id)
    if interaction.user.id != interaction.guild.owner_id and not is_owner(interaction.user):
        return await interaction.response.send_message("⛔ Apenas o dono do servidor ou responsável configurado pode abrir o painel.", ephemeral=True)
    if not cfg.get("owner_role_id") and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("Configure primeiro o cargo responsável como dono do painel.", ephemeral=True)
    embed = discord.Embed(
        title="🛡️ DISCORD GUARDIAN",
        description="**Central de proteção e administração**\n\n"
        f"📋 Logs: {('<#'+str(cfg['log_channel_id'])+'>') if cfg.get('log_channel_id') else 'Não configurado'}\n"
        f"🚧 Canal protegido: {('<#'+str(cfg['guard_channel_id'])+'>') if cfg.get('guard_channel_id') else 'Não configurado'}\n"
        f"🤖 Administração IA: {'🟢 Ligada' if cfg.get('admin_mode') else '🔴 Desligada'}\n"
        f"💬 Atendimento Gemini: {'🟢 Ligado' if cfg.get('ai_enabled') else '🔴 Desligado'}",
        color=discord.Color.blurple())
    await interaction.response.send_message(embed=embed, view=SecurityPanel(interaction.guild), ephemeral=True)

@bot.event
async def on_member_join(member):
    cfg = get_config(member.guild.id)
    # Newly added bots are denied by default. Add trusted bot IDs to trusted_bots manually if needed.
    if member.bot:
        with db() as con:
            trusted = con.execute("SELECT 1 FROM trusted_bots WHERE guild_id=? AND user_id=?",
                                  (member.guild.id, member.id)).fetchone()
        if not trusted:
            await punish(member.guild, member, "Bot recém-adicionado não está na lista de bots confiáveis.")
            return
    # Heuristic only: new account + rapid join waves are logged, not automatically punished.
    age_days = (discord.utils.utcnow() - member.created_at).total_seconds() / 86400
    if age_days < 3:
        await log_event(member.guild, f"👀 Conta recente entrou: {member.mention} — criada há {age_days:.1f} dias. Sinal de risco, não prova de conta roubada.")

@bot.event
async def on_message(message):
    if message.author.bot or not message.guild:
        return
    cfg = get_config(message.guild.id)
    member = message.author if isinstance(message.author, discord.Member) else None
    if not member:
        return
    # Protected warning channel: delete member posts immediately after Discord delivers the event.
    if cfg.get("guard_channel_id") == message.channel.id:
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        if not is_owner(member):
            await apply_strike(member, "Mensagem/comando enviado no canal reservado de segurança.")
        return
    # Detect common raid/nuke command patterns in visible message content.
    if RAID_TERMS.search(message.content) and not is_owner(member):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        await apply_strike(member, "Tentativa de comando/termo de raid detectada.")
        return
    # Optional Gemini support in ticket channels/threads. Does not execute Discord commands.
    if cfg.get("admin_mode") and cfg.get("ai_enabled") and is_ticket_context(message.channel):
        if message.content.startswith(("!", "/", "?")):
            return
        context = []
        for role in message.guild.roles:
            if role.name != "@everyone":
                context.append(f"Cargo: {role.name}")
        for channel in message.guild.text_channels:
            if channel.category:
                context.append(f"Canal: {channel.name} (categoria {channel.category.name})")
        context_text = "\n".join(context[:80])
        async with message.channel.typing():
            answer = await gemini_reply(message.content, context_text)
        try:
            await message.reply(answer, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
    await bot.process_commands(message)

@bot.event
async def on_guild_channel_delete(channel):
    await log_event(channel.guild, f"🚨 Canal apagado: **{channel.name}** (`{channel.id}`). Verifique os registros de auditoria do Discord.")

@bot.event
async def on_guild_role_delete(role):
    await log_event(role.guild, f"🚨 Cargo apagado: **{role.name}** (`{role.id}`). Verifique os registros de auditoria do Discord.")

if not TOKEN:
    raise SystemExit("Defina DISCORD_TOKEN no arquivo .env")
bot.run(TOKEN)
