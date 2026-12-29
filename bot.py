import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

import db
import publisher
from config import BOT_TOKEN
from handlers import router


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("Не задана переменная BOT_TOKEN")
    db.init()
    bot = Bot(BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=False)
    await bot.set_my_commands([BotCommand(command="menu", description="Меню"),
                               BotCommand(command="help", description="Все команды")])
    task = asyncio.create_task(publisher.scheduler(bot))
    try:
        await dp.start_polling(bot, allowed_updates=["message", "edited_message", "callback_query"])
    finally:
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
