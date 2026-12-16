import os
import re
import time
import asyncio
import logging
import sqlite3
from datetime import timedelta
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
DB_PATH = os.getenv("DB_PATH", "guardian.sqlite3")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("security-pro")

RAID_TERMS = re.compile(
    r"(?i)(?:^|\s)(?:\?nuke|/nuke|!nuke|\.nuke|\?raid|/raid|!raid|"
    r"massban|masskick|deleteroles|deletechannels|server.?nuke)(?:\s|$)"
)
GREETINGS = re.compile(r"(?i)^\s*(oi|ol[aá]|e\s*a[ií]|opa|bom dia|boa tarde|boa noite|hello|hi)[!?.\s]*$")
MAX_TIMEOUT_DAYS = 28
STRIKE_TIMEOUT_SECONDS = 60 * 60


def db():
    con = sqlite3.connect(DB_PATH, timeout=20)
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
        # Safe migrations for databases created by earlier versions.
        columns = {row[1] for row in con.execute("PRAGMA table_info(config)")}
        for name, declaration in {
            "owner_role_id": "INTEGER", "log_channel_id": "INTEGER", "guard_channel_id": "INTEGER",
            "admin_mode": "INTEGER DEFAULT 0", "auto_setup": "INTEGER DEFAULT 0",
            "ai_enabled": "INTEGER DEFAULT 0", "ticket_category_id": "INTEGER"
        }.items():
            if name not in columns:
                con.execute(f"ALTER TABLE config ADD COLUMN {name} {declaration}")


def get_config(guild_id: int) -> dict:
    with db() as con:
        row = con.execute("SELECT * FROM config WHERE guild_id=?", (guild_id,)).fetchone()
        return dict(row) if row else {}


def set_config(guild_id: int, **values):
    allowed = {"owner_role_id", "log_channel_id", "guard_channel_id", "admin_mode", "auto_setup", "ai_enabled", "ticket_category_id"}
    values = {key: value for key, value in values.items() if key in allowed}
    if not values:
        return
    with db() as con:
        con.execute("INSERT OR IGNORE INTO config(guild_id) VALUES(?)", (guild_id,))
        for key, value in values.items():
            con.execute(f"UPDATE config SET {key}=? WHERE guild_id=?", (value, guild_id))


def is_owner(member: discord.Member) -> bool:
    cfg = get_config(member.guild.id)
    role_id = cfg.get("owner_role_id")
    return member.id == member.guild.owner_id or bool(role_id and any(role.id == role_id for role in member.roles))


def bot_member(guild: discord.Guild) -> Optional[discord.Member]:
    return guild.me or (guild.get_member(bot.user.id) if bot.user else None)


async def log_event(guild: discord.Guild, message: str):
    cfg = get_config(guild.id)
    channel = guild.get_channel(cfg.get("log_channel_id") or 0)
    if isinstance(channel, discord.TextChannel):
        try:
            await channel.send(message[:1900], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.exception("Não consegui enviar o log")


def staff_overwrites(guild: discord.Guild, *, private: bool):
    me = bot_member(guild)
    if me is None:
        raise RuntimeError("Não consegui localizar o membro do bot no servidor.")
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=not private,
            send_messages=False,
            add_reactions=False,
            create_public_threads=False,
            create_private_threads=False,
        ),
        me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_messages=True),
    }
    cfg = get_config(guild.id)
    responsible_role = guild.get_role(cfg.get("owner_role_id") or 0)
    if responsible_role:
        overwrites[responsible_role] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        )
    for role in guild.roles:
        if role.permissions.administrator:
            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
    return overwrites


async def ensure_channel(guild: discord.Guild, name: str, topic: str, *, private: bool):
    overwrites = staff_overwrites(guild, private=private)
    channel = discord.utils.get(guild.text_channels, name=name)
    if channel:
        await channel.edit(topic=topic, overwrites=overwrites, reason="Atualização da configuração SECURITY PRO")
        return channel
    return await guild.create_text_channel(
        name=name,
        topic=topic,
        overwrites=overwrites,
        reason="Configuração automática SECURITY PRO",
    )


async def auto_setup(guild: discord.Guild):
    me = bot_member(guild)
    if me is None or not me.guild_permissions.manage_channels:
        raise PermissionError("Preciso da permissão **Gerenciar Canais**.")
    logs = await ensure_channel(
        guild, "security-pro-logs", "🔒 Logs privados do SECURITY PRO.", private=True
    )
    guard = await ensure_channel(
        guild, "📢・avisos-oficiais", "📢 Canal somente para avisos da equipe. Membros não podem enviar mensagens ou negociar aqui.", private=False
    )
    set_config(guild.id, log_channel_id=logs.id, guard_channel_id=guard.id, auto_setup=1)
    try:
        await guard.send(
            "🛡️ **AVISOS OFICIAIS — SECURITY PRO**\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ Este canal é exclusivo para comunicados da equipe.\n"
            "🚫 Não é permitido anunciar, negociar ou enviar mensagens aqui.\n"
            "🔐 Para atendimento, utilize os canais de suporte/tickets.\n"
            "━━━━━━━━━━━━━━━━━━━━"
        )
    except discord.HTTPException:
        log.exception("Canais criados, mas não consegui publicar o aviso")
    return logs, guard


async def punish(guild: discord.Guild, member: discord.Member, reason: str, timeout_seconds=None, ban=False):
    if member.id == guild.owner_id or member.guild_permissions.administrator:
        await log_event(guild, f"⚠️ Ação automática ignorada para {member.mention}: possui privilégios administrativos. Motivo: {reason}")
        return
    me = bot_member(guild)
    if me is None or member.top_role >= me.top_role:
        await log_event(guild, f"⚠️ Não consegui moderar {member.mention}: cargo acima/igual ao meu.")
        return
    try:
        if ban:
            await member.ban(reason=reason, delete_message_seconds=0)
            await log_event(guild, f"⛔ **BANIMENTO**: {member} (`{member.id}`) — {reason}")
        elif timeout_seconds:
            await member.timeout(timedelta(seconds=min(timeout_seconds, MAX_TIMEOUT_DAYS * 86400)), reason=reason)
            await log_event(guild, f"🔇 **TIMEOUT**: {member} (`{member.id}`) — {reason}")
        else:
            await member.kick(reason=reason)
            await log_event(guild, f"🚪 **EXPULSÃO**: {member} (`{member.id}`) — {reason}")
    except discord.Forbidden:
        await log_event(guild, f"❌ Falha ao moderar {member.mention}: verifique permissões e posição do cargo do bot.")
    except discord.HTTPException as exc:
        await log_event(guild, f"❌ Falha na moderação de {member.mention}: {exc}")


async def apply_strike(member: discord.Member, reason: str):
    with db() as con:
        row = con.execute("SELECT count FROM strikes WHERE guild_id=? AND user_id=?", (member.guild.id, member.id)).fetchone()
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
        await member.send(f"🛡️ **SECURITY PRO**\n⚠️ Infração registrada: **{count}/3**.\n📌 Motivo: {reason}\n🔨 Medida aplicada: **{action}**.")
    except discord.HTTPException:
        pass
    await log_event(member.guild, f"📋 {member.mention}: **{count}/3 advertências** — {reason} — {action}")


async def gemini_reply(prompt: str, context: str) -> Optional[str]:
    if not GEMINI_API_KEY:
        return "🤖 O atendimento automático está sem a chave GEMINI_API_KEY. A equipe humana poderá continuar o atendimento."
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "system_instruction": {"parts": [{"text": (
            "Você é o atendente oficial do servidor SECURITY PRO. Responda em português brasileiro, "
            "com educação, clareza e poucos emojis. Use apenas o contexto fornecido; nunca invente preços, "
            "estoque, regras, links ou promessas. Se não souber, diga que vai encaminhar à equipe."
        )}]},
        "contents": [{"parts": [{"text": f"Contexto do servidor e canal:\n{context}\n\nMensagem recebida:\n{prompt}"}]}],
        "generationConfig": {"temperature": 0.35, "maxOutputTokens": 500},
    }
    timeout = aiohttp.ClientTimeout(total=25)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=payload) as response:
                data = await response.json(content_type=None)
                if response.status != 200:
                    log.error("Gemini HTTP %s: %s", response.status, str(data)[:1500])
                    return "⚠️ Não consegui consultar o Gemini agora. Confira a chave, o modelo e a API no Google AI Studio; um atendente humano poderá ajudar."
                candidates = data.get("candidates") or []
                parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
                answer = "\n".join(part.get("text", "") for part in parts if part.get("text"))
                return answer[:1900] if answer else "⚠️ O Gemini não retornou uma resposta. Um atendente humano poderá ajudar."
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        log.exception("Falha de conexão com Gemini: %s", exc)
        return "⚠️ O atendimento por IA está temporariamente indisponível. Um atendente humano poderá ajudar."


def is_ticket_context(channel) -> bool:
    if isinstance(channel, discord.Thread):
        return True
    if isinstance(channel, discord.TextChannel):
        name = channel.name.lower()
        return any(word in name for word in ("ticket", "suporte", "atendimento", "pedido"))
    return False


async def build_server_context(message: discord.Message) -> str:
    guild = message.guild
    lines = [f"Servidor: {guild.name}", f"Canal: {message.channel.name}"]
    if isinstance(message.channel, discord.Thread) and message.channel.parent:
        lines.append(f"Canal principal: {message.channel.parent.name}")
    elif isinstance(message.channel, discord.TextChannel) and message.channel.category:
        lines.append(f"Categoria: {message.channel.category.name}")
    lines.extend(f"Cargo disponível: {role.name}" for role in guild.roles if role.name != "@everyone")
    # Recent messages provide the actual ticket context without sending an entire channel history.
    try:
        history = [m async for m in message.channel.history(limit=8, before=message, oldest_first=True) if not m.author.bot]
        lines.extend(f"{m.author.display_name}: {m.content[:400]}" for m in history)
    except (discord.Forbidden, discord.HTTPException):
        pass
    return "\n".join(lines[:35])


class RolePicker(discord.ui.RoleSelect):
    def __init__(self, guild_id: int):
        super().__init__(placeholder="Selecione o cargo responsável", min_values=1, max_values=1, row=0)
        self.guild_id = guild_id

    async def callback(self, interaction: discord.Interaction):
        set_config(self.guild_id, owner_role_id=self.values[0].id)
        await interaction.response.send_message(f"✅ Cargo responsável definido: {self.values[0].mention}", ephemeral=True)


class ConfigChannelPicker(discord.ui.ChannelSelect):
    def __init__(self, guild_id: int, setting: str, placeholder: str, row: int):
        super().__init__(
            channel_types=[discord.ChannelType.text], min_values=1, max_values=1,
            placeholder=placeholder, row=row
        )
        self.guild_id = guild_id
        self.setting = setting

    async def callback(self, interaction: discord.Interaction):
        channel = self.values[0]
        if not isinstance(channel, discord.TextChannel):
            return await interaction.response.send_message("Selecione um canal de texto.", ephemeral=True)
        set_config(self.guild_id, **{self.setting: channel.id})
        label = "Canal de logs" if self.setting == "log_channel_id" else "Canal de avisos"
        await interaction.response.send_message(f"✅ {label} definido: {channel.mention}", ephemeral=True)


class SecurityPanel(discord.ui.View):
    def __init__(self, guild: discord.Guild):
        super().__init__(timeout=300)
        self.guild = guild
        self.add_item(RolePicker(guild.id))
        self.add_item(ConfigChannelPicker(guild.id, "log_channel_id", "Escolha o canal de LOGS", 1))
        self.add_item(ConfigChannelPicker(guild.id, "guard_channel_id", "Escolha o canal de AVISOS (somente equipe)", 2))
        self.refresh_labels()

    def refresh_labels(self):
        cfg = get_config(self.guild.id)
        self.admin_mode = bool(cfg.get("admin_mode"))
        self.ai_mode = bool(cfg.get("ai_enabled"))
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.custom_id == "security:admin":
                child.label = "Administrar: LIGADO" if self.admin_mode else "Administrar: DESLIGADO"
                child.emoji = "🟢" if self.admin_mode else "🔴"
                child.style = discord.ButtonStyle.success if self.admin_mode else discord.ButtonStyle.danger
            elif isinstance(child, discord.ui.Button) and child.custom_id == "security:ai":
                child.label = "Atendimento IA: LIGADO" if self.ai_mode else "Atendimento IA: DESLIGADO"
                child.emoji = "🟢" if self.ai_mode else "🤖"
                child.style = discord.ButtonStyle.success if self.ai_mode else discord.ButtonStyle.secondary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not is_owner(interaction.user):
            await interaction.response.send_message("⛔ Somente o dono ou cargo responsável pode usar este painel.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Configuração automática", emoji="⚙️", style=discord.ButtonStyle.primary, row=3)
    async def setup(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            logs, guard = await auto_setup(self.guild)
            await interaction.followup.send(
                f"✅ **Configuração concluída!**\n📋 Logs: {logs.mention}\n📢 Avisos: {guard.mention}\n"
                "🔒 O canal de avisos está bloqueado para mensagens de membros.", ephemeral=True
            )
        except Exception as exc:
            log.exception("Erro na configuração automática")
            await interaction.followup.send(f"❌ Não foi possível configurar: {str(exc)[:700]}", ephemeral=True)

    @discord.ui.button(label="Administrar", emoji="🔴", style=discord.ButtonStyle.danger, row=4, custom_id="security:admin")
    async def admin_toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        new_value = not bool(get_config(self.guild.id).get("admin_mode"))
        set_config(self.guild.id, admin_mode=int(new_value))
        self.refresh_labels()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Atendimento IA", emoji="🤖", style=discord.ButtonStyle.secondary, row=4, custom_id="security:ai")
    async def ai_toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        new_value = not bool(get_config(self.guild.id).get("ai_enabled"))
        set_config(self.guild.id, ai_enabled=int(new_value))
        self.refresh_labels()
        await interaction.response.edit_message(view=self)


class Guardian(commands.Bot):
    async def setup_hook(self):
        init_db()
        synced = await self.tree.sync()
        log.info("Comandos sincronizados: %s", len(synced))


intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True
bot = Guardian(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    log.info("SECURITY PRO conectado como %s (%s)", bot.user, bot.user.id)


@bot.tree.command(name="security", description="Abre o painel de proteção SECURITY PRO")
async def security(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return await interaction.response.send_message("Use este comando dentro de um servidor.", ephemeral=True)
    cfg = get_config(interaction.guild.id)
    if interaction.user.id != interaction.guild.owner_id and not is_owner(interaction.user):
        return await interaction.response.send_message("⛔ Apenas o dono ou responsável configurado pode abrir o painel.", ephemeral=True)
    logs_label = f"<#${cfg['log_channel_id']}>".replace("$", "") if cfg.get("log_channel_id") else "Não configurado"
    guard_label = f"<#${cfg['guard_channel_id']}>".replace("$", "") if cfg.get("guard_channel_id") else "Não configurado"
    embed = discord.Embed(
        title="🛡️ SECURITY PRO",
        description=(
            "**Central de proteção e administração**\n\n"
            f"📋 Logs: {logs_label}\n"
            f"📢 Avisos: {guard_label}\n"
            f"🤖 Administração: {'🟢 Ligada' if cfg.get('admin_mode') else '🔴 Desligada'}\n"
            f"💬 Atendimento Gemini: {'🟢 Ligado' if cfg.get('ai_enabled') else '🔴 Desligado'}"
        ),
        color=discord.Color.from_rgb(0, 150, 255),
    )
    await interaction.response.send_message(embed=embed, view=SecurityPanel(interaction.guild), ephemeral=True)


@bot.event
async def on_member_join(member: discord.Member):
    if member.bot:
        with db() as con:
            trusted = con.execute("SELECT 1 FROM trusted_bots WHERE guild_id=? AND user_id=?", (member.guild.id, member.id)).fetchone()
        if not trusted:
            await punish(member.guild, member, "Bot recém-adicionado não está na lista de bots confiáveis.")
            return
    age_days = (discord.utils.utcnow() - member.created_at).total_seconds() / 86400
    if age_days < 3:
        await log_event(member.guild, f"👀 Conta recente entrou: {member.mention} — criada há {age_days:.1f} dias.")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild or not isinstance(message.author, discord.Member):
        return
    cfg = get_config(message.guild.id)
    member = message.author

    if cfg.get("guard_channel_id") == message.channel.id:
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        if not is_owner(member):
            await apply_strike(member, "Tentativa de mensagem no canal reservado para avisos oficiais.")
        return

    if RAID_TERMS.search(message.content) and not is_owner(member):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        await apply_strike(member, "Tentativa de comando/termo de raid detectada.")
        return

    # Resposta imediata para saudações comuns, mesmo fora de tickets.
    if GREETINGS.fullmatch(message.content):
        try:
            await message.reply(f"Olá, {member.mention}! 👋 Como posso ajudar?", mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.exception("Não consegui responder à saudação")
        return

    # O Gemini só responde em tickets/threads quando as duas opções estão ligadas.
    if cfg.get("admin_mode") and cfg.get("ai_enabled") and is_ticket_context(message.channel):
        context_text = await build_server_context(message)
        try:
            async with message.channel.typing():
                answer = await gemini_reply(message.content, context_text)
            if answer:
                await message.reply(answer, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.exception("Não consegui publicar a resposta do atendimento")

    await bot.process_commands(message)


@bot.event
async def on_guild_channel_delete(channel: discord.abc.GuildChannel):
    await log_event(channel.guild, f"🚨 Canal apagado: **{channel.name}** (`{channel.id}`). Verifique os registros de auditoria.")


@bot.event
async def on_guild_role_delete(role: discord.Role):
    await log_event(role.guild, f"🚨 Cargo apagado: **{role.name}** (`{role.id}`). Verifique os registros de auditoria.")


if not TOKEN:
    raise SystemExit("Defina DISCORD_TOKEN nas variáveis do Railway.")

bot.run(TOKEN)
