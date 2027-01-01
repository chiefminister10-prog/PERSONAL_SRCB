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
    "Sirf `/autoforward` bhejo, bot step-by-step maangega:\n"
    "**Step 1:** Destination channel/group ka ID\n"
    "**Step 2:** Source private group ki post ka link\n\n"
    "• Pehle `/login` usi account se karo jo private group ka member hai\n"
    "• Destination channel/group me bot ko **admin** banao\n"
    "• Sirf setup ke baad ke naye posts jayenge\n"
    "• Purane posts chahiye to link ke baad `from` likho — us post se "
    "latest tak saare aayenge\n"
    "• Range bhi de sakte ho: `https://t.me/c/1234567890/50-60`\n\n"
    "Ek saath bhi de sakte ho:\n"
    "`/autoforward https://t.me/c/1234567890/55 -1009876543210`\n\n"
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


def parse_source_range(link):
    """Range link: t.me/c/<chat>/<from>-<to> ya topic wala
    t.me/c/<chat>/<topic>/<from>-<to>. (chat_id, from_id, to_id) ya None."""
    match = re.search(
        r"(?:t\.me|telegram\.me)/c/(\d+)/(?:\d+/)?(\d+)\s*-\s*(\d+)", link or ""
    )
    if not match:
        return None
    chat_id = int("-100" + match.group(1))
    from_id, to_id = int(match.group(2)), int(match.group(3))
    if to_id < from_id:
        from_id, to_id = to_id, from_id
    return chat_id, from_id, to_id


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

                end_id = config.get("end_id")
                if end_id and last_id >= end_id:
                    # range khatam: beech ke purane posts skip karke
                    # setup ke time ke latest se aage ke naye posts lo
                    skip_to = config.get("skip_to") or last_id
                    if last_id < skip_to:
                        last_id = skip_to
                        await db.update_autoforward_last(user_id, last_id)
                    config["end_id"] = None
                    config["skip_to"] = None
                    await db.update_autoforward_fields(
                        user_id, {"end_id": None, "skip_to": None}
                    )
                    end_id = None
                if end_id:
                    latest_id = min(latest_id, end_id)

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


async def _ask(client, user_id, text):
    """User se jawab maango. Timeout par None."""
    try:
        return await client.ask(
            user_id, text, filters=filters.text, timeout=300
        )
    except asyncio.TimeoutError:
        return None


async def _check_destination(client, dest_id):
    """(dest_chat, error_text) — bot destination me admin hai ya nahi."""
    try:
        dest_chat = await client.get_chat(dest_id)
        member = await client.get_chat_member(dest_chat.id, client.me.id)
    except Exception as e:
        return None, (
            f"Destination check nahi hua: `{e}`\n"
            "Bot ko destination channel/group me add karke admin banao, phir try karo."
        )
    if member.status not in (
        enums.ChatMemberStatus.ADMINISTRATOR,
        enums.ChatMemberStatus.OWNER,
    ):
        return None, (
            "Destination me bot admin nahi hai. Pehle bot ko destination "
            "channel/group me **admin** banao (post karne ki permission ke saath)."
        )
    privileges = getattr(member, "privileges", None)
    if privileges is not None and not privileges.can_post_messages:
        return None, (
            "Bot destination me admin hai lekin **post karne ki permission** nahi hai. "
            "Admin permissions me 'Post Messages' on karo."
        )
    return dest_chat, None


async def _finish_setup(client, message, source_id, marker_id, dest_id, backfill, end_id=None):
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
    dest_chat, dest_error = await _check_destination(client, dest_id)
    if dest_error:
        return await status.edit(dest_error + "\nPhir `/autoforward` dobara bhejo.")

    note = ""
    if end_id:
        end_id = min(end_id, latest_id)
        last_id = marker_id - 1
        note = (
            f"\nRange ke {max(end_id - marker_id + 1, 0)} posts (id {marker_id}–{end_id}) "
            "destination me aane lagenge, uske baad naye posts auto-forward honge. "
            "Zyada posts hain to time lagega, beech me band karna ho to "
            "`/autoforward_stop` bhejo."
        )
    elif backfill:
        last_id = marker_id - 1
        note = (
            f"\nPurane lagbhag {max(latest_id - marker_id + 1, 0)} posts "
            f"(id {marker_id}–{latest_id}) destination me aane lagenge, "
            "phir naye posts bhi auto-forward honge. Zyada posts hain to "
            "time lagega aur Telegram beech me wait bhi kara sakta hai — "
            "bot khud ruk-ruk kar aage badhega, band karna ho to "
            "`/autoforward_stop` bhejo."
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
        "end_id": end_id,
        "skip_to": latest_id if end_id else None,
    }
    await db.set_autoforward(user_id, config)
    await _start_listener(client, user_id, config, session)
    await status.edit(
        "**Auto-forward chalu ho gaya ✅**\n\n"
        f"Source: **{config['source_title']}**\n"
        f"Destination: **{config['dest_title']}**\n"
        + ("Purane posts aane lagenge." if (backfill or end_id)
           else "Ab source me jo naya post aayega, wo destination par aa jayega "
                "(lagbhag 20 second ke andar).")
        + note
        + "\n\nStatus: `/autoforward_status`  •  Band karna: `/autoforward_stop`"
    )


@Client.on_message(filters.private & filters.command("autoforward"))
async def autoforward_setup(client: Client, message: Message):
    args = message.command[1:]

    # purana tareeka: /autoforward <link> <destination> [from]
    if args:
        backfill = bool(args[-1].lower() == "from")
        if backfill:
            args = args[:-1]
        if len(args) != 2:
            return await message.reply(USAGE)
        range_parsed = parse_source_range(args[0])
        parsed = parse_source_link(args[0])
        if not parsed:
            return await message.reply(
                "Source link galat hai. Private group/channel ki post ka link bhejo, "
                "jaise `https://t.me/c/1234567890/55` ya range "
                "`https://t.me/c/1234567890/50-60`\n\n" + USAGE
            )
        dest_id = parse_destination(args[1])
        if dest_id is None:
            return await message.reply(
                "Destination galat hai. Destination channel/group ka `-100...` ID "
                "ya `@username` bhejo.\n\n" + USAGE
            )
        source_id, marker_id = parsed
        end_id = range_parsed[2] if range_parsed else None
        return await _finish_setup(
            client, message, source_id, marker_id, dest_id,
            backfill or bool(range_parsed), end_id=end_id,
        )

    # naya tareeka: pehle destination ID, phir source post ka link
    user_id = message.from_user.id
    if not await db.get_session(user_id):
        return await message.reply(
            "Pehle `/login` karo — auto-forward tumhare apne account se chalega, "
            "jo private group ka member hai. Phir `/autoforward` bhejo."
        )

    dest_id = None
    dest_title = None
    for _ in range(3):
        answer = await _ask(
            client, user_id,
            "**Step 1/2 — Destination bhejo**\n\n"
            "Jis channel/group me posts auto-forward karne hain, uska ID bhejo:\n"
            "`-1009876543210` ya `@channelusername`\n\n"
            "Dhyan rahe: us destination me bot **admin** hona chahiye, "
            "post karne ki permission ke saath.\n"
            "Setup band karna hai to `/cancel` bhejo.",
        )
        if answer is None:
            return await message.reply(
                "Time khatam ho gaya, setup band kar diya. Dobara `/autoforward` bhejo."
            )
        if answer.text.strip().lower() == "/cancel":
            return await answer.reply("**Auto-forward setup cancel kar diya.**")
        dest_id = parse_destination(answer.text)
        if dest_id is None:
            await answer.reply(
                "Ye destination samajh nahi aaya. `-100...` wala ID ya "
                "`@username` bhejo."
            )
            continue
        dest_chat, dest_error = await _check_destination(client, dest_id)
        if dest_error:
            await answer.reply(dest_error + "\nTheek karke destination dobara bhejo.")
            dest_id = None
            continue
        dest_id = dest_chat.id
        dest_title = getattr(dest_chat, "title", str(dest_chat.id))
        break
    if dest_id is None:
        return await message.reply(
            "Destination set nahi hua, setup band kar diya. "
            "Bot ko destination me admin banakar dobara `/autoforward` bhejo."
        )

    for _ in range(3):
        answer = await _ask(
            client, user_id,
            f"**Step 2/2 — Source post ka link bhejo**\n\n"
            f"Destination set ho gaya: **{dest_title}** ✅\n\n"
            "Ab jis private group/channel se auto-forward karna hai, "
            "uski kisi post ka link bhejo:\n"
            "`https://t.me/c/1234567890/55`\n\n"
            "Purane posts bhi chahiye to link ke baad `from` likho, jaise:\n"
            "`https://t.me/c/1234567890/55 from`\n"
            "Ya range do, jaise: `https://t.me/c/1234567890/50-60`\n"
            "Setup band karna hai to `/cancel` bhejo.",
        )
        if answer is None:
            return await message.reply(
                "Time khatam ho gaya, setup band kar diya. Dobara `/autoforward` bhejo."
            )
        text = answer.text.strip()
        if text.lower() == "/cancel":
            return await answer.reply("**Auto-forward setup cancel kar diya.**")
        backfill = text.lower().endswith(" from")
        if backfill:
            text = text[:-5].strip()
        range_parsed = parse_source_range(text)
        parsed = parse_source_link(text)
        if not parsed:
            await answer.reply(
                "Ye link samajh nahi aaya. Private group/channel ki post ka "
                "link bhejo, jaise `https://t.me/c/1234567890/55` ya range "
                "`https://t.me/c/1234567890/50-60`"
            )
            continue
        source_id, marker_id = parsed
        end_id = range_parsed[2] if range_parsed else None
        return await _finish_setup(
            client, answer, source_id, marker_id, dest_id,
            backfill or bool(range_parsed), end_id=end_id,
        )
    return await message.reply(
        "Source link set nahi hua, setup band kar diya. Dobara `/autoforward` bhejo."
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
