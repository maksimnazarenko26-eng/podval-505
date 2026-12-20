import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import ChatPermissions, Message

from database import init_db, get_or_create_user, get_stats, claim_daily

TOKEN = os.getenv("BOT_TOKEN")
dp = Dispatcher()

WELCOME = (
    "Добро пожаловать в Подвал 505.\n"
    "Здесь здравый смысл оставляют у входа.\n\n"
    "Команды: /help — помощь, /profile — профиль, /daily — ежедневная награда."
)


async def sender_is_admin(message: Message, bot: Bot) -> bool:
    if message.chat.type == "private" or message.from_user is None:
        await message.answer("Эта команда работает только в группе.")
        return False
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if member.status not in ("creator", "administrator"):
        await message.answer("Эта команда доступна только администраторам группы.")
        return False
    return True


def replied_user(message: Message):
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user
    return None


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
        "/daily — ежедневная награда\n\n"
        "Модерация (ответь командой на сообщение участника):\n"
        "/ban — заблокировать\n"
        "/kick — удалить из группы\n"
        "/mute [минуты] — ограничить сообщения (по умолчанию 10 минут)\n"
        "/unmute — снять ограничение"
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


@dp.message(Command("ban"))
async def ban_member(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    user = replied_user(message)
    if user is None:
        await message.answer("Ответь командой /ban на сообщение участника.")
        return
    try:
        await bot.ban_chat_member(message.chat.id, user.id)
        await message.answer(f"🚪 {user.full_name} отправлен за дверь. Ключ изъят.")
    except TelegramBadRequest:
        await message.answer("Не получилось заблокировать участника. Проверь права бота и статус цели.")


@dp.message(Command("kick"))
async def kick_member(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    user = replied_user(message)
    if user is None:
        await message.answer("Ответь командой /kick на сообщение участника.")
        return
    try:
        await bot.ban_chat_member(message.chat.id, user.id)
        await bot.unban_chat_member(message.chat.id, user.id, only_if_banned=True)
        await message.answer(f"👢 {user.full_name} удалён из группы. Вернуться может самостоятельно.")
    except TelegramBadRequest:
        await message.answer("Не получилось удалить участника. Проверь права бота и статус цели.")


@dp.message(Command("mute"))
async def mute_member(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    user = replied_user(message)
    if user is None:
        await message.answer("Ответь командой /mute на сообщение участника. Пример: /mute 15")
        return

    parts = (message.text or "").split(maxsplit=1)
    try:
        minutes = int(parts[1]) if len(parts) > 1 else 10
        if not 1 <= minutes <= 10080:
            raise ValueError
    except ValueError:
        await message.answer("Укажи срок от 1 до 10080 минут. Например: /mute 15")
        return

    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    permissions = ChatPermissions(
        can_send_messages=False,
        can_send_audios=False,
        can_send_documents=False,
        can_send_photos=False,
        can_send_videos=False,
        can_send_video_notes=False,
        can_send_voice_notes=False,
        can_send_polls=False,
        can_send_other_messages=False,
        can_add_web_page_previews=False,
    )
    try:
        await bot.restrict_chat_member(
            message.chat.id, user.id, permissions=permissions, until_date=until
        )
        await message.answer(f"🔇 {user.full_name} отправлен в режим тишины на {minutes} мин.")
    except TelegramBadRequest:
        await message.answer("Не получилось выдать мут. Проверь права бота и статус цели.")


@dp.message(Command("unmute"))
async def unmute_member(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    user = replied_user(message)
    if user is None:
        await message.answer("Ответь командой /unmute на сообщение участника.")
        return
    try:
        chat = await bot.get_chat(message.chat.id)
        permissions = chat.permissions or ChatPermissions(
            can_send_messages=True,
            can_send_audios=True,
            can_send_documents=True,
            can_send_photos=True,
            can_send_videos=True,
            can_send_video_notes=True,
            can_send_voice_notes=True,
            can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
        )
        await bot.restrict_chat_member(
            message.chat.id, user.id, permissions=permissions
        )
        await message.answer(f"🔊 {user.full_name} снова может говорить. Постарайся не зря.")
    except TelegramBadRequest:
        await message.answer("Не получилось снять мут. Проверь права бота и статус цели.")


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
