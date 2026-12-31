import asyncio
import os
import re
import tempfile

from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait
from pyrogram.types import Message

from config import API_HASH, API_ID
from database.db import db

POLL_SECONDS = 20
BATCH_LIMIT = 50
BACKFILL_LIMIT = 100
MAX_FAILURES = 5
MAX_FILE_SIZE = 1950 * 1024 * 1024  # bot upload limit ke neeche rakho

USAGE = (
    "**Auto-forward setup**\n\n"
    "`/autoforward <private group post link> <destination ID>`\n\n"
    "Example:\n"
    "`/autoforward https://t.me/c/1234567890/55 -1009876543210`\n\n"
    "• Pehle `/login` usi account se karo jo private group ka member hai\n"
    "• Destination channel/group me bot ko **admin** banao\n"
    "• Sirf setup ke baad ke naye posts jayenge\n"
    "• Link wale post se purane posts bhi chahiye to aakhir me `from` lagao "
    f"(max {BACKFILL_LIMIT} posts):\n"
    "`/autoforward https://t.me/c/1234567890/55 -1009876543210 from`\n\n"
    "Status: `/autoforward_status`  •  Band karna: `/autoforward_stop`"
)

# user_id -> {"task": asyncio.Task, "config": dict}
_active = {}


def parse_source_link(link):
    """t.me/c/<chat>/<msg> ya topic wala t.me/c/<chat>/<topic>/<msg>."""
    match = re.search(r"(?:t\.me|telegram\.me)/c/(\d+)/(\d+)(?:/(\d+))?", link or "")
    if not match:
        return None
    chat_id = int("-100" + match.group(1))
    message_id = int(match.group(3) or match.group(2))
    return chat_id, message_id


def parse_destination(raw):
    raw = (raw or "").strip()
    match = re.search(r"(?:t\.me|telegram\.me)/([A-Za-z0-9_]{4,})", raw)
    if match:
        return "@" + match.group(1)
    if raw.startswith("@"):
        return raw
    try:
        value = int(raw)
    except ValueError:
        return None
    if value > 0:
        # bare channel/group id ko -100 wale form me badlo
        return int("-100" + str(value))
    return value


def _media_of(msg):
    for kind in ("photo", "video", "document", "audio", "voice",
                 "animation", "sticker", "video_note"):
        media = getattr(msg, kind, None)
        if media:
            return kind, media
    return None, None


async def _deliver(bot, acc, dest_id, msg):
    """Ek post destination par bhejo. Forward tag nahi aayega:
    text seedha, media download karke dobara upload."""
    if msg.text:
        await bot.send_message(dest_id, msg.text, entities=msg.entities)
        return

    kind, media = _media_of(msg)
    if not kind:
        return  # poll/location/service type posts skip

    file_size = getattr(media, "file_size", 0) or 0
    if file_size > MAX_FILE_SIZE:
        raise ValueError("file 2GB se badi hai, bot upload nahi kar sakta")

    caption = msg.caption
    caption_entities = msg.caption_entities
    tmpdir = tempfile.mkdtemp(prefix="autoforward_")
    file_path = None
    try:
        file_path = await acc.download_media(
            msg, file_name=os.path.join(tmpdir, "post")
        )
        if not file_path:
            raise ValueError("media download nahi hua")

        if kind == "photo":
            await bot.send_photo(dest_id, file_path, caption=caption,
                                 caption_entities=caption_entities)
        elif kind == "video":
            await bot.send_video(
                dest_id, file_path, caption=caption,
                caption_entities=caption_entities,
                duration=getattr(media, "duration", 0) or 0,
                width=getattr(media, "width", 0) or 0,
                height=getattr(media, "height", 0) or 0,
                supports_streaming=True,
            )
        elif kind == "document":
            await bot.send_document(dest_id, file_path, caption=caption,
                                    caption_entities=caption_entities)
        elif kind == "audio":
            await bot.send_audio(
                dest_id, file_path, caption=caption,
                caption_entities=caption_entities,
                duration=getattr(media, "duration", 0) or 0,
                performer=getattr(media, "performer", None),
                title=getattr(media, "title", None),
            )
        elif kind == "voice":
            await bot.send_voice(dest_id, file_path, caption=caption,
                                 caption_entities=caption_entities)
        elif kind == "animation":
            await bot.send_animation(dest_id, file_path, caption=caption,
                                     caption_entities=caption_entities)
        elif kind == "sticker":
            await bot.send_sticker(dest_id, file_path)
        elif kind == "video_note":
            await bot.send_video_note(
                dest_id, file_path,
                duration=getattr(media, "duration", 0) or 0,
                length=getattr(media, "length", 0) or 0,
            )
    finally:
        if file_path and os.path.exists(file_path):
            try:
                os.remove(file_path)
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


async def _notify(bot, user_id, text):
    try:
        await bot.send_message(user_id, text)
    except Exception:
        pass


async def _run(bot, user_id, config, session):
    source_id = config["source_id"]
    dest_id = config["dest_id"]
    last_id = int(config.get("last_id") or 0)
    acc = Client(
        f"autoforward_{user_id}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session,
        in_memory=True,
    )
    failures = 0
    skip_notices = 0
    try:
        await acc.connect()
        while True:
            # logout ho gaya ya session badal gaya to listener band
            current_session = await db.get_session(user_id)
            if current_session != session:
                await db.set_autoforward_enabled(user_id, False)
                await _notify(
                    bot, user_id,
                    "**Auto-forward band ho gaya** — logout/session change ho gaya. "
                    "Dobara chalu karne ke liye `/login` karke `/autoforward` setup karo.",
                )
                break

            try:
                latest_id = last_id
                async for latest in acc.get_chat_history(source_id, limit=1):
                    latest_id = latest.id

                if latest_id > last_id:
                    end_id = min(latest_id, last_id + BATCH_LIMIT)
                    for message_id in range(last_id + 1, end_id + 1):
                        msg = await acc.get_messages(source_id, message_id)
                        if msg and not msg.empty and not msg.service:
                            try:
                                await _deliver(bot, acc, dest_id, msg)
                            except FloodWait:
                                raise
                            except Exception as e:
                                print(f"autoforward skip {user_id}/{message_id}: {e}")
                                if skip_notices < 3:
                                    skip_notices += 1
                                    await _notify(
                                        bot, user_id,
                                        f"Ek post forward nahi hua (post id {message_id}): "
                                        f"`{e}` — use skip kar diya, baaki chalte rahenge.",
                                    )
                        last_id = message_id
                        await db.update_autoforward_last(user_id, last_id)
                        await asyncio.sleep(2)
                failures = 0
            except FloodWait as e:
                # countdown/loop nahi, chup-chaap wait karke wahi se aage
                await asyncio.sleep(min(e.value, 300) + 5)
                continue
            except asyncio.CancelledError:
                raise
            except Exception as e:
                failures += 1
                print(f"autoforward error {user_id} ({failures}/{MAX_FAILURES}): {e}")
                if failures >= MAX_FAILURES:
                    await db.set_autoforward_enabled(user_id, False)
                    await _notify(
                        bot, user_id,
                        "**Auto-forward ruk gaya** — baar-baar error aa raha hai "
                        f"(`{e}`). Session expire ho sakta hai ya destination me bot "
                        "admin nahi raha. Check karke `/autoforward` dobara setup karo.",
                    )
                    break
                await asyncio.sleep(30)
                continue

            await asyncio.sleep(POLL_SECONDS)
    except asyncio.CancelledError:
        pass
    finally:
        try:
            await acc.disconnect()
        except Exception:
            pass
        entry = _active.get(user_id)
        if entry and entry["task"] is asyncio.current_task():
            _active.pop(user_id, None)


async def _start_listener(bot, user_id, config, session):
    await _stop_listener(user_id)
    task = asyncio.create_task(_run(bot, user_id, config, session))
    _active[user_id] = {"task": task, "config": config}


async def _stop_listener(user_id):
    entry = _active.pop(user_id, None)
    if entry and not entry["task"].done():
        entry["task"].cancel()
        try:
            await entry["task"]
        except Exception:
            pass


async def restore_autoforwards(bot):
    """Bot restart ke baad saved auto-forward dobara chalu karo.
    Beech ke missed posts last_id se aage badhkar aa jayenge."""
    try:
        configs = await db.get_all_autoforwards()
    except Exception as e:
        print(f"autoforward restore failed: {e}")
        return
    for config in configs:
        if not config.get("enabled", True):
            continue
        user_id = config["user_id"]
        session = await db.get_session(user_id)
        if not session:
            await db.set_autoforward_enabled(user_id, False)
            continue
        await _start_listener(bot, user_id, config, session)
        print(f"autoforward restored for {user_id}")


@Client.on_message(filters.private & filters.command("autoforward"))
async def autoforward_setup(client: Client, message: Message):
    args = message.command[1:]
    backfill = bool(args and args[-1].lower() == "from")
    if backfill:
        args = args[:-1]
    if len(args) != 2:
        return await message.reply(USAGE)

    parsed = parse_source_link(args[0])
    if not parsed:
        return await message.reply(
            "Source link galat hai. Private group/channel ki post ka link bhejo, "
            "jaise `https://t.me/c/1234567890/55`\n\n" + USAGE
        )
    source_id, marker_id = parsed
    dest_id = parse_destination(args[1])
    if dest_id is None:
        return await message.reply(
            "Destination galat hai. Destination channel/group ka `-100...` ID "
            "ya `@username` bhejo.\n\n" + USAGE
        )
    if dest_id == source_id:
        return await message.reply("Source aur destination ek hi chat nahi ho sakte.")

    user_id = message.from_user.id
    session = await db.get_session(user_id)
    if not session:
        return await message.reply(
            "Pehle `/login` karo — auto-forward tumhare apne account se chalega, "
            "jo private group ka member hai."
        )

    status = await message.reply("Source group scan kar raha hoon…")
    acc = Client(
        f"autoforward_check_{user_id}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=session,
        in_memory=True,
    )
    try:
        await acc.connect()
        marker = await acc.get_messages(source_id, marker_id)
        if not marker or marker.empty:
            return await status.edit(
                "Us link wali post nahi mili. Check karo: link sahi hai aur "
                "tumhara logged-in account us private group ka member hai."
            )
        source_chat = await acc.get_chat(source_id)
        latest_id = marker_id
        async for latest in acc.get_chat_history(source_id, limit=1):
            latest_id = latest.id
    except FloodWait as e:
        return await status.edit(
            f"Telegram ne rate limit lagaya hai, {e.value} second baad dobara try karo. "
            "Tab tak baar-baar command mat bhejo."
        )
    except Exception as e:
        return await status.edit(
            f"Source group scan nahi hua: `{e}`\n"
            "Session expire ho sakta hai — `/logout` karke dobara `/login` karo, "
            "phir setup karo."
        )
    finally:
        try:
            await acc.disconnect()
        except Exception:
            pass

    # destination me bot admin hai ya nahi
    try:
        dest_chat = await client.get_chat(dest_id)
        member = await client.get_chat_member(dest_chat.id, client.me.id)
        if member.status not in (
            enums.ChatMemberStatus.ADMINISTRATOR,
            enums.ChatMemberStatus.OWNER,
        ):
            return await status.edit(
                "Destination me bot admin nahi hai. Pehle bot ko destination "
                "channel/group me **admin** banao (post karne ki permission ke saath), "
                "phir ye command dobara bhejo."
            )
        privileges = getattr(member, "privileges", None)
        if privileges is not None and not privileges.can_post_messages:
            return await status.edit(
                "Bot destination me admin hai lekin **post karne ki permission** nahi hai. "
                "Admin permissions me 'Post Messages' on karke dobara try karo."
            )
    except Exception as e:
        return await status.edit(
            f"Destination check nahi hua: `{e}`\n"
            "Bot ko destination channel/group me add karke admin banao, phir try karo."
        )

    note = ""
    if backfill:
        last_id = marker_id - 1
        if latest_id - last_id > BACKFILL_LIMIT:
            last_id = latest_id - BACKFILL_LIMIT
            note = (
                f"\nLink wali post bahut purani hai, isliye sirf latest "
                f"{BACKFILL_LIMIT} posts se shuru kar raha hoon."
            )
    else:
        last_id = latest_id

    config = {
        "user_id": user_id,
        "source_id": source_id,
        "source_title": getattr(source_chat, "title", str(source_id)),
        "dest_id": dest_chat.id,
        "dest_title": getattr(dest_chat, "title", str(dest_chat.id)),
        "last_id": last_id,
        "enabled": True,
    }
    await db.set_autoforward(user_id, config)
    await _start_listener(client, user_id, config, session)
    await status.edit(
        "**Auto-forward chalu ho gaya ✅**\n\n"
        f"Source: **{config['source_title']}**\n"
        f"Destination: **{config['dest_title']}**\n"
        + ("Link wali post se posts aane lagenge." if backfill
           else "Ab source me jo naya post aayega, wo destination par aa jayega "
                "(lagbhag 20 second ke andar).")
        + note
        + "\n\nStatus: `/autoforward_status`  •  Band karna: `/autoforward_stop`"
    )


@Client.on_message(filters.private & filters.command("autoforward_status"))
async def autoforward_status(client: Client, message: Message):
    user_id = message.from_user.id
    config = await db.get_autoforward(user_id)
    if not config:
        return await message.reply(
            "Auto-forward setup nahi hai.\n\n" + USAGE
        )
    entry = _active.get(user_id)
    running = bool(entry and not entry["task"].done())
    await message.reply(
        "**Auto-forward status**\n\n"
        f"Source: **{config.get('source_title', config['source_id'])}**\n"
        f"Destination: **{config.get('dest_title', config['dest_id'])}**\n"
        f"Chal raha hai: **{'Haan ✅' if running else 'Nahi ❌'}**\n"
        f"Last forwarded post id: `{config.get('last_id', 0)}`"
        + ("" if running else
           "\n\nBand hai to `/login` check karke `/autoforward` dobara setup karo.")
    )


@Client.on_message(filters.private & filters.command("autoforward_stop"))
async def autoforward_stop(client: Client, message: Message):
    user_id = message.from_user.id
    config = await db.get_autoforward(user_id)
    await _stop_listener(user_id)
    if config:
        await db.delete_autoforward(user_id)
        await message.reply(
            "**Auto-forward band kar diya.**\n"
            f"{config.get('source_title', '')} → {config.get('dest_title', '')} "
            "ab forward nahi hoga."
        )
    else:
        await message.reply("Auto-forward setup hi nahi tha, band karne ko kuch nahi hai.")
