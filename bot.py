import asyncio

from pyrogram import Client
from pyrogram.errors import FloodWait
from pyrogram.types import BotCommand
from config import API_ID, API_HASH, BOT_TOKEN

BOT_COMMANDS = [
    BotCommand("start", "Start the bot and check if it's working"),
    BotCommand("help", "Get detailed usage instructions"),
    BotCommand("login", "Login with your Telegram string session"),
    BotCommand("logout", "Logout from your current session"),
    BotCommand("cancel", "Cancel any ongoing operation"),
    BotCommand("autoforward", "Auto-forward new posts from a private group"),
    BotCommand("autoforward_status", "Check auto-forward status"),
    BotCommand("autoforward_stop", "Stop auto-forward"),
    BotCommand("ping", "Check if the bot is alive"),
    BotCommand("id", "Get your ID and chat ID"),
    BotCommand("status", "Check bot, login and auto-forward status"),
    BotCommand("broadcast", "Admin only: message all users"),
    BotCommand("users", "Admin only: total users count"),
]

class Bot(Client):

    def __init__(self):
        super().__init__(
            "beastxsrcb",
            api_id=API_ID,
            api_hash=API_HASH,
            bot_token=BOT_TOKEN,
            plugins=dict(root="plugins"),
            workers=50,
            sleep_threshold=10
        )

    async def start(self):
        # Telegram login par flood-wait de to crash-loop mat banao:
        # process zinda rakho, wait khatam hote hi khud start ho jao.
        for attempt in range(1, 7):
            try:
                await super().start()
                break
            except FloodWait as e:
                wait = e.value + 15
                print(
                    f"Telegram flood-wait on login: {e.value}s. "
                    f"Bot {wait}s wait karke dobara try karega "
                    f"(attempt {attempt}/6). Redeploy/restart mat karo.",
                    flush=True,
                )
                if attempt == 6:
                    raise
                await asyncio.sleep(wait)
        try:
            await self.set_bot_commands(BOT_COMMANDS)
        except Exception as e:
            print(f"Failed to set bot commands: {e}")
        try:
            from plugins.autoforward import restore_autoforwards
            asyncio.create_task(restore_autoforwards(self))
        except Exception as e:
            print(f"Failed to restore auto-forwards: {e}")
        print('Bot Started Powered By @B3ASTX_BOTS')

    async def stop(self, *args):
        await super().stop()
        print('Bot Stopped Bye')

Bot().run()
