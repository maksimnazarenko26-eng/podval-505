import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from database import init_db, get_or_create_user, get_stats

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
        "/daily — ежедневная награда (скоро)\n\n"
        "Модерация и развлечения появятся в следующих обновлениях."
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
async def daily_soon(message: Message):
    await message.answer("Ежедневная награда пока спит. Разбудим её в следующем обновлении.")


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
        raise RuntimeError("Не задан BOT_TOKEN. Добавь токен в GitHub Secrets.")
    await init_db()
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
