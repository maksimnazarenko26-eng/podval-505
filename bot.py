import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from database import init_db, get_or_create_user, get_stats, claim_daily

TOKEN = os.getenv("BOT_TOKEN")
dp = Dispatcher()

WELCOME = (
    "Добро пожаловать в Подвал 505.\n"
    "Здесь здравый смысл оставляют у входа.\n\n"
    "Команды: /help — помощь, /profile — профиль, /daily — ежедневная награда."
)


@dp.message(CommandStart())
async def start(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    await message.answer(WELCOME)


@dp.message(Command("help"))
async def help_command(message: Message):
    await message.answer(
        "Команды Подвала 505:\n"
        "/start — начать\n"
        "/help — список команд\n"
        "/profile — твой профиль\n"
        "/daily — получить ежедневную награду\n\n"
        "Заходи каждый день — подвал любит постоянных жильцов."
    )


@dp.message(Command("profile"))
async def profile(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    stats = await get_stats(message.from_user.id)
    await message.answer(
        f"🕯 Профиль: {message.from_user.full_name}\n"
        f"Уровень: {stats['level']}\n"
        f"Монеты: {stats['coins']}\n"
        f"Опыт: {stats['xp']}"
    )


@dp.message(Command("daily"))
async def daily(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    result = await claim_daily(message.from_user.id)

    if not result["claimed"]:
        await message.answer(
            "Ты уже забрал сегодняшнюю подачку.\n"
            "Следующая выдача — после смены календаря. Не пытайся обмануть время, оно здесь главный администратор."
        )
        return

    text = (
        "🪙 Ежедневная награда получена!\n"
        f"+{result['coins']} монет\n"
        f"+{result['xp']} опыта"
    )
    if result["level_up"]:
        text += f"\n\n⬆️ Новый уровень: {result['level']}!"
    await message.answer(text)


@dp.message(F.new_chat_members)
async def welcome_new_members(message: Message):
    for member in message.new_chat_members:
        await message.answer(
            f"Здравствуй, {member.full_name}. Добро пожаловать в Подвал 505. "
            "Выход там же, где и здравый смысл — где-то потерялся."
        )


async def main():
    logging.basicConfig(level=logging.INFO)
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN. Добавь токен в переменные окружения хостинга.")
    await init_db()
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
