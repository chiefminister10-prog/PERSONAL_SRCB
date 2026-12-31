import asyncio
import os
import time

from pyrogram import Client, filters
from pyrogram.errors import FloodWait, InputUserDeactivated, UserIsBlocked
from pyrogram.types import Message

from database.db import db

try:
    from config import ADMINS as _CONFIG_ADMINS
except Exception:
    _CONFIG_ADMINS = []

_STARTED_AT = time.time()
_broadcast_running = False


def _parse_admins():
    admins = set()
    for raw in (_CONFIG_ADMINS, os.environ.get("ADMINS", "")):
        if raw is None:
            continue
        if isinstance(raw, (list, tuple, set)):
            parts = list(raw)
        else:
            parts = str(raw).replace(";", ",").replace(" ", ",").split(",")
        for part in parts:
            try:
                value = int(str(part).strip())
            except (TypeError, ValueError):
                continue
            if value:
                admins.add(value)
    return admins


def _is_admin(user_id):
    return user_id in _parse_admins()


def _uptime_text():
    seconds = int(time.time() - _STARTED_AT)
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


@Client.on_message(filters.command("ping"))
async def ping_command(client: Client, message: Message):
    started = time.time()
    reply = await message.reply("**Pong!**")
    elapsed_ms = int((time.time() - started) * 1000)
    await reply.edit(f"**Pong! 🏓**\nResponse time: `{elapsed_ms} ms`")


@Client.on_message(filters.command("id"))
async def id_command(client: Client, message: Message):
    lines = [
        f"**Your ID:** `{message.from_user.id}`",
        f"**Chat ID:** `{message.chat.id}`",
    ]
    reply = message.reply_to_message
    if reply:
        if reply.from_user:
            lines.append(f"**Replied user ID:** `{reply.from_user.id}`")
        if reply.forward_from:
            lines.append(f"**Forwarded from user ID:** `{reply.forward_from.id}`")
        if reply.forward_from_chat:
            lines.append(
                f"**Forwarded from chat ID:** `{reply.forward_from_chat.id}`"
            )
        lines.append(f"**Replied message ID:** `{reply.id}`")
    await message.reply("\n".join(lines))


@Client.on_message(filters.private & filters.command("status"))
async def status_command(client: Client, message: Message):
    user_id = message.from_user.id
    session = await db.get_session(user_id)
    config = await db.get_autoforward(user_id)

    if config:
        autoforward_text = (
            f"{'Chalu ✅' if config.get('enabled', True) else 'Band ❌'} "
            f"({config.get('source_title', config['source_id'])} → "
            f"{config.get('dest_title', config['dest_id'])})"
        )
    else:
        autoforward_text = "Setup nahi hai"

    await message.reply(
        "**Bot Status**\n\n"
        "**Bot:** Chal raha hai ✅\n"
        f"**Uptime:** `{_uptime_text()}`\n"
        f"**Login:** {'Login hai ✅' if session else 'Login nahi hai ❌ — /login karo'}\n"
        f"**Auto-forward:** {autoforward_text}"
    )


@Client.on_message(filters.private & filters.command("users"))
async def users_command(client: Client, message: Message):
    if not _is_admin(message.from_user.id):
        return await message.reply(
            "Ye command sirf admin ke liye hai. "
            "Admin ID `ADMINS` env variable me honi chahiye."
        )
    total = await db.total_users_count()
    await message.reply(f"**Total users:** `{total}`")


@Client.on_message(filters.private & filters.command("broadcast"))
async def broadcast_command(client: Client, message: Message):
    global _broadcast_running
    if not _is_admin(message.from_user.id):
        return await message.reply(
            "Ye command sirf admin ke liye hai. "
            "Admin ID `ADMINS` env variable me honi chahiye."
        )
    if _broadcast_running:
        return await message.reply("Ek broadcast pehle se chal raha hai, uske khatam hone ka wait karo.")

    reply = message.reply_to_message
    text = None
    if not reply:
        parts = (message.text or "").split(None, 1)
        text = parts[1].strip() if len(parts) > 1 else ""
        if not text:
            return await message.reply(
                "**Broadcast kaise karein**\n\n"
                "• `/broadcast tumhara message`\n"
                "• ya kisi message par reply karke sirf `/broadcast` bhejo — "
                "photo/video sab users ko copy ho jayega"
            )

    _broadcast_running = True
    status = await message.reply("**Broadcast shuru ho raha hai…**")
    sent = blocked = failed = 0
    try:
        cursor = await db.get_all_users()
        async for user in cursor:
            user_id = user.get("id")
            if not user_id:
                continue
            while True:
                try:
                    if reply:
                        await client.copy_message(user_id, message.chat.id, reply.id)
                    else:
                        await client.send_message(user_id, text)
                    sent += 1
                    break
                except FloodWait as e:
                    await asyncio.sleep(min(e.value, 300) + 5)
                except (UserIsBlocked, InputUserDeactivated):
                    blocked += 1
                    break
                except Exception:
                    failed += 1
                    break
            if (sent + blocked + failed) % 25 == 0:
                try:
                    await status.edit(
                        f"**Broadcast chal raha hai…**\n"
                        f"Bheja: `{sent}` • Blocked: `{blocked}` • Failed: `{failed}`"
                    )
                except Exception:
                    pass
            await asyncio.sleep(0.1)
    finally:
        _broadcast_running = False

    await status.edit(
        "**Broadcast khatam ✅**\n\n"
        f"Bheja gaya: `{sent}` users ko\n"
        f"Blocked/deactivated: `{blocked}`\n"
        f"Failed: `{failed}`"
    )
