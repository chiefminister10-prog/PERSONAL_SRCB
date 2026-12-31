import asyncio
import os
import re
import shutil
import tempfile

import pyrogram
from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait, UsernameNotOccupied
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import API_HASH, API_ID, ERROR_MESSAGE
from database.db import db
from plugins.strings import HELP_TXT


class batch_temp(object):
    IS_BATCH = {}


def _errors_enabled():
    if isinstance(ERROR_MESSAGE, str):
        return ERROR_MESSAGE.strip().lower() in ("true", "1", "yes")
    return bool(ERROR_MESSAGE)


async def _report_error(client, message, error):
    if _errors_enabled():
        try:
            await client.send_message(
                message.chat.id, f"Error: {error}", reply_to_message_id=message.id
            )
        except Exception:
            pass


async def _status_updater(client, chat_id, status_message, state, label):
    """Progress percentage status message me dikhao.
    Koi status file nahi banti, isliye 'No such file' wala error aa hi nahi sakta."""
    last_shown = None
    try:
        while True:
            await asyncio.sleep(10)
            percent = state.get("percent")
            if percent is None or percent == last_shown:
                continue
            last_shown = percent
            try:
                await client.edit_message_text(
                    chat_id, status_message.id, f"**{label}:** **{percent:.1f}%**"
                )
            except Exception:
                pass
    except asyncio.CancelledError:
        pass


def _progress(current, total, state):
    if total:
        state["percent"] = current * 100 / total


@Client.on_message(filters.command(["start"]))
async def send_start(client: Client, message: Message):
    if not await db.is_user_exist(message.from_user.id):
        await db.add_user(message.from_user.id, message.from_user.first_name)
    buttons = [[
        InlineKeyboardButton("❣️ Developer", url="https://t.me/B34STXBOT")
    ], [
        InlineKeyboardButton('🤖 ᴜᴘᴅᴀᴛᴇ ᴄʜᴀɴɴᴇʟ', url='https://t.me/B3ASTX_BOTS')
    ]]
    reply_markup = InlineKeyboardMarkup(buttons)
    await client.send_message(
        chat_id=message.chat.id,
        text=f"<b>👋 Hi {message.from_user.mention}, I am Save Restricted Content Bot, I can send you restricted content by its post link.\n\nFor downloading restricted content /login first.\n\nKnow how to use bot by - /help</b>",
        reply_markup=reply_markup,
        reply_to_message_id=message.id
    )
    return


@Client.on_message(filters.command(["help"]))
async def send_help(client: Client, message: Message):
    await client.send_message(
        chat_id=message.chat.id,
        text=f"{HELP_TXT}"
    )


@Client.on_message(filters.command(["cancel"]))
async def send_cancel(client: Client, message: Message):
    batch_temp.IS_BATCH[message.from_user.id] = True
    await client.send_message(
        chat_id=message.chat.id,
        text="**Batch Successfully Cancelled.**"
    )


def _parse_link(text):
    """Post link se (kind, chat, from_id, to_id) nikalo.
    kind: 'private' | 'bot' | 'public' | 'invite' | None"""
    invite = re.search(r"(?:t\.me|telegram\.me)/(?:\+|joinchat/)([A-Za-z0-9_-]+)", text)
    if invite:
        return "invite", text.strip(), None, None

    private = re.search(
        r"(?:t\.me|telegram\.me)/c/(\d+)/(?:\d+/)?(\d+)(?:\s*-\s*(\d+))?", text
    )
    if private:
        from_id = int(private.group(2))
        to_id = int(private.group(3)) if private.group(3) else from_id
        return "private", int("-100" + private.group(1)), from_id, to_id

    bot = re.search(
        r"(?:t\.me|telegram\.me)/b/([A-Za-z0-9_]+)/(\d+)(?:\s*-\s*(\d+))?", text
    )
    if bot:
        from_id = int(bot.group(2))
        to_id = int(bot.group(3)) if bot.group(3) else from_id
        return "bot", bot.group(1), from_id, to_id

    public = re.search(
        r"(?:t\.me|telegram\.me)/([A-Za-z0-9_]+)/(\d+)(?:\s*-\s*(\d+))?", text
    )
    if public:
        from_id = int(public.group(2))
        to_id = int(public.group(3)) if public.group(3) else from_id
        return "public", public.group(1), from_id, to_id

    return None, None, None, None


@Client.on_message(filters.text & filters.private)
async def save(client: Client, message: Message):
    if "t.me/" not in message.text and "telegram.me/" not in message.text:
        return
    if batch_temp.IS_BATCH.get(message.from_user.id) is False:
        return await message.reply_text("**One Task Is Already Processing. Wait For Complete It. If You Want To Cancel This Task Then Use - /cancel**")

    kind, chat, from_id, to_id = _parse_link(message.text)
    if kind is None:
        return await message.reply_text(
            "**Link samajh nahi aaya.** Post ka link bhejo, jaise "
            "`https://t.me/c/1234567890/55` ya `https://t.me/channelname/55`"
        )
    if kind != "invite" and to_id < from_id:
        from_id, to_id = to_id, from_id

    user_data = await db.get_session(message.from_user.id)
    if user_data is None:
        return await message.reply("**For Downloading Restricted Content You Have To /login First.**")

    batch_temp.IS_BATCH[message.from_user.id] = False
    acc = Client(
        f"saverestricted_{message.from_user.id}",
        session_string=user_data,
        api_hash=API_HASH,
        api_id=API_ID,
        in_memory=True,
    )
    try:
        try:
            await acc.connect()
        except Exception:
            return await message.reply("**Your Login Session Expired. So /logout First Then Login Again By - /login**")

        if kind == "invite":
            try:
                joined = await acc.join_chat(chat)
                title = getattr(joined, "title", "chat")
                return await message.reply(
                    f"**Joined:** {title}\nAb us chat ki post ka link bhejo."
                )
            except Exception as e:
                return await message.reply(f"**Join nahi hua:** `{e}`")

        for msgid in range(from_id, to_id + 1):
            if batch_temp.IS_BATCH.get(message.from_user.id):
                break
            try:
                if kind in ("private", "bot"):
                    await handle_private(client, acc, message, chat, msgid)
                else:
                    # public
                    try:
                        msg = await client.get_messages(chat, msgid)
                    except UsernameNotOccupied:
                        await client.send_message(
                            message.chat.id,
                            "The username is not occupied by anyone",
                            reply_to_message_id=message.id,
                        )
                        break
                    try:
                        await client.copy_message(
                            message.chat.id, msg.chat.id, msg.id,
                            reply_to_message_id=message.id,
                        )
                    except Exception:
                        await handle_private(client, acc, message, chat, msgid)
            except FloodWait as e:
                await message.reply(
                    f"**Telegram rate limit:** {e.value} second wait karo, "
                    "phir link dobara bhejo. Tab tak baar-baar try mat karo."
                )
                break
            except Exception as e:
                await _report_error(client, message, e)

            await asyncio.sleep(3)
    finally:
        batch_temp.IS_BATCH[message.from_user.id] = True
        try:
            await acc.disconnect()
        except Exception:
            pass


# handle private
async def handle_private(client, acc, message: Message, chatid, msgid):
    msg: Message = await acc.get_messages(chatid, msgid)
    if not msg or msg.empty:
        return
    msg_type = get_message_type(msg)
    if not msg_type:
        return
    chat = message.chat.id
    if batch_temp.IS_BATCH.get(message.from_user.id):
        return

    if msg_type == "Text":
        await client.send_message(
            chat, msg.text, entities=msg.entities,
            reply_to_message_id=message.id,
        )
        return

    smsg = await client.send_message(
        message.chat.id, '**Downloading**', reply_to_message_id=message.id
    )
    tmpdir = tempfile.mkdtemp(prefix="srcb_")
    file = None
    thumb_path = None
    try:
        down_state = {}
        updater = asyncio.create_task(
            _status_updater(client, chat, smsg, down_state, "Downloaded")
        )
        try:
            file = await acc.download_media(
                msg,
                file_name=os.path.join(tmpdir, "post"),
                progress=_progress,
                progress_args=[down_state],
            )
        finally:
            updater.cancel()
        if not file or not os.path.exists(file):
            raise ValueError("Media download nahi hua")
        if batch_temp.IS_BATCH.get(message.from_user.id):
            return

        caption = msg.caption
        caption_entities = msg.caption_entities

        media = getattr(msg, msg_type.lower(), None)
        thumbs = getattr(media, "thumbs", None) if media else None
        if msg_type in ("Document", "Video", "Audio") and thumbs:
            try:
                thumb_path = await acc.download_media(
                    thumbs[0].file_id,
                    file_name=os.path.join(tmpdir, "thumb.jpg"),
                )
            except Exception:
                thumb_path = None

        try:
            await client.edit_message_text(chat, smsg.id, '**Uploading**')
        except Exception:
            pass
        up_state = {}
        updater = asyncio.create_task(
            _status_updater(client, chat, smsg, up_state, "Uploaded")
        )
        try:
            if msg_type == "Document":
                await client.send_document(
                    chat, file, thumb=thumb_path, caption=caption,
                    caption_entities=caption_entities,
                    reply_to_message_id=message.id,
                    progress=_progress, progress_args=[up_state],
                )
            elif msg_type == "Video":
                await client.send_video(
                    chat, file, thumb=thumb_path, caption=caption,
                    caption_entities=caption_entities,
                    duration=msg.video.duration, width=msg.video.width,
                    height=msg.video.height, supports_streaming=True,
                    reply_to_message_id=message.id,
                    progress=_progress, progress_args=[up_state],
                )
            elif msg_type == "Animation":
                await client.send_animation(
                    chat, file, caption=caption,
                    caption_entities=caption_entities,
                    reply_to_message_id=message.id,
                )
            elif msg_type == "Sticker":
                await client.send_sticker(
                    chat, file, reply_to_message_id=message.id
                )
            elif msg_type == "Voice":
                await client.send_voice(
                    chat, file, caption=caption,
                    caption_entities=caption_entities,
                    reply_to_message_id=message.id,
                    progress=_progress, progress_args=[up_state],
                )
            elif msg_type == "Audio":
                await client.send_audio(
                    chat, file, thumb=thumb_path, caption=caption,
                    caption_entities=caption_entities,
                    duration=msg.audio.duration,
                    performer=msg.audio.performer, title=msg.audio.title,
                    reply_to_message_id=message.id,
                    progress=_progress, progress_args=[up_state],
                )
            elif msg_type == "Photo":
                await client.send_photo(
                    chat, file, caption=caption,
                    caption_entities=caption_entities,
                    reply_to_message_id=message.id,
                )
            elif msg_type == "VideoNote":
                await client.send_video_note(
                    chat, file, duration=msg.video_note.duration,
                    length=msg.video_note.length,
                    reply_to_message_id=message.id,
                )
        finally:
            updater.cancel()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        try:
            await smsg.delete()
        except Exception:
            pass


# get the type of message
def get_message_type(msg: pyrogram.types.messages_and_media.message.Message):
    if getattr(msg, "document", None):
        return "Document"
    if getattr(msg, "video", None):
        return "Video"
    if getattr(msg, "animation", None):
        return "Animation"
    if getattr(msg, "sticker", None):
        return "Sticker"
    if getattr(msg, "voice", None):
        return "Voice"
    if getattr(msg, "audio", None):
        return "Audio"
    if getattr(msg, "photo", None):
        return "Photo"
    if getattr(msg, "video_note", None):
        return "VideoNote"
    if getattr(msg, "text", None):
        return "Text"
    return None
