import asyncio
import logging
import os
import random
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import ChatPermissions, Message

from database import (init_db, get_or_create_user, get_stats, claim_daily, give_reputation, add_warning, get_warning_count, add_mod_log, create_report, get_open_reports, resolve_report, get_recent_mod_log, award_activity, buy_item, get_inventory, consume_item, save_active_mute, get_active_mute, clear_active_mute, award_minigame, get_leaderboard)
from events import router as events_router, init_events, maybe_start_event

TOKEN = os.getenv("BOT_TOKEN")
dp = Dispatcher()
dp.include_router(events_router)

# Базовые правила автомодерации. Список можно расширять.
BAD_WORDS = (
    "бля", "хуй", "пизд", "еба", "ёба", "ебл", "мудак",
)
MAX_MESSAGES = 5
FLOOD_WINDOW = 8
WARNINGS_TO_MUTE = 3
WARNINGS_TO_BAN = 5
MUTE_MINUTES = 10

# Счётчики работают в памяти и сбрасываются при перезапуске бота.
message_times = defaultdict(deque)
recent_texts = defaultdict(deque)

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


def violation_reason(message: Message):
    body = (message.text or message.caption or "").lower()
    if not body:
        return None

    normalized = re.sub(r"[^а-яёa-z0-9]+", "", body)
    if any(word in normalized for word in BAD_WORDS):
        return "оскорбления и ненормативная лексика"

    has_link = bool(
        re.search(r"(https?://|www\.|t\.me/|telegram\.me/)", body, re.IGNORECASE)
    )
    if has_link:
        return "ссылки без разрешения администрации"

    if len(body) > 8 and body.count("!") >= 8:
        return "злоупотребление знаками"

    return None


async def moderate_message(message: Message, bot: Bot):
    if message.chat.type not in ("group", "supergroup") or message.from_user is None:
        return
    if message.from_user.is_bot:
        return

    try:
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status in ("creator", "administrator"):
            return
    except TelegramBadRequest:
        return

    reason = violation_reason(message)
    key = (message.chat.id, message.from_user.id)
    now = time.monotonic()
    history = message_times[key]
    while history and now - history[0] > FLOOD_WINDOW:
        history.popleft()
    history.append(now)

    if reason is None and len(history) > MAX_MESSAGES:
        reason = "флуд (слишком много сообщений за короткое время)"

    if reason is None:
        text = (message.text or message.caption or "").strip().lower()
        if text:
            repeated = recent_texts[key]
            while repeated and now - repeated[0][0] > 30:
                repeated.popleft()
            if any(old_text == text for _, old_text in repeated):
                reason = "повтор одинаковых сообщений"
            repeated.append((now, text))

    if reason is None:
        return

    try:
        await message.delete()
    except TelegramBadRequest:
        # Без права удаления бот не сможет убрать нарушение.
        return

    count = await add_warning(
        message.chat.id, message.from_user.id, message.from_user.full_name, reason
    )

    if count >= WARNINGS_TO_BAN:
        try:
            await bot.ban_chat_member(message.chat.id, message.from_user.id)
            await add_mod_log(
                message.chat.id, message.from_user.id, message.from_user.full_name,
                "autoban", f"Достигнуто {count} предупреждений; последнее нарушение: {reason}"
            )
            await message.answer(
                f"⛔ {message.from_user.full_name} получил автоматический бан. "
                f"Накоплено предупреждений: {count}. Подвал закрывает дверь."
            )
        except TelegramBadRequest:
            await message.answer(
                f"⚠️ {message.from_user.full_name}: предупреждение {count}. "
                "Автобан не сработал — проверь права бота."
            )
    elif count == WARNINGS_TO_MUTE:
        try:
            until = datetime.now(timezone.utc) + timedelta(minutes=MUTE_MINUTES)
            await bot.restrict_chat_member(
                message.chat.id,
                message.from_user.id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=until,
            )
            await save_active_mute(message.chat.id, message.from_user.id, until.isoformat())
            await add_mod_log(
                message.chat.id, message.from_user.id, message.from_user.full_name,
                "automute", f"{MUTE_MINUTES} минут; {reason}"
            )
            await message.answer(
                f"🔇 {message.from_user.full_name} получил мут на {MUTE_MINUTES} минут. "
                f"Предупреждение {count}/{WARNINGS_TO_BAN}. Причина: {reason}."
            )
        except TelegramBadRequest:
            await message.answer(
                f"⚠️ {message.from_user.full_name}: предупреждение {count}. "
                "Не удалось выдать мут — проверь права бота."
            )
    else:
        await message.answer(
            f"⚠️ {message.from_user.full_name}, нарушение: {reason}. "
            f"Предупреждение {count}/{WARNINGS_TO_BAN}. "
            f"На третьем — мут, на пятом — автобан."
        )


SHOP_ITEMS = {
    "фонарь": ("Фонарь смотрителя", 300, "В личном чате с ботом сокращает мут на 15 минут."),
    "значок": ("Значок Подвала 505", 500, "Официальная принадлежность к сомнительному учреждению."),
    "чай": ("Подвальный чай", 150, "В личном чате с ботом сокращает мут на 5 минут."),
    "корона": ("Корона тараканьего короля", 1000, "В личном чате с ботом полностью снимает мут."),
    "варн": ("Жетон предупреждения", 200, "Одноразовый жетон: позволяет выдать предупреждение участнику."),
    "мут": ("Печать тишины", 500, "Одноразовый предмет: позволяет выдать мут на 10 минут."),
}


@dp.message(Command("shop"))
async def shop_command(message: Message):
    lines = ["🛒 Магазин Подвала 505", "Покупка: /buy название"]
    for item_id, (name, price, description) in SHOP_ITEMS.items():
        lines.append(f"\n{name} — {price} 🪙\n{description}\nКоманда: /buy {item_id}")
    await message.answer("\n".join(lines))


@dp.message(Command("buy"))
async def buy_command(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Напиши, что купить. Например: /buy фонарь")
        return
    item_id = parts[1].strip().lower()
    item = SHOP_ITEMS.get(item_id)
    if item is None:
        await message.answer("Такого товара нет. Посмотри /shop.")
        return
    name, price, description = item
    result = await buy_item(message.from_user.id, item_id, name, price)
    if result == "not_enough":
        stats = await get_stats(message.from_user.id)
        await message.answer(f"Не хватает монет. Цена: {price} 🪙, у тебя: {stats['coins']} 🪙.")
    elif result == "ok":
        stats = await get_stats(message.from_user.id)
        await message.answer(f"✅ Куплено: {name}.\nОстаток: {stats['coins']} 🪙\nПредмет добавлен в /inventory.")
    else:
        await message.answer("Сначала напиши /start.")


async def use_item_command(message: Message, bot: Bot, item_id: str):
    if not await sender_is_admin(message, bot):
        return
    user = replied_user(message)
    if user is None:
        await message.answer("Ответь этой командой на сообщение участника.")
        return
    if user.id == message.from_user.id:
        await message.answer("На самого себя предмет не действует. Даже Подвал не настолько безнадёжен.")
        return
    try:
        target = await bot.get_chat_member(message.chat.id, user.id)
        if target.status in ("creator", "administrator"):
            await message.answer("На администрацию эти предметы не действуют.")
            return
    except TelegramBadRequest:
        await message.answer("Не удалось проверить участника.")
        return

    if not await consume_item(message.from_user.id, item_id):
        item_name = "жетон предупреждения" if item_id == "варн" else "печать тишины"
        await message.answer(f"У тебя нет предмета «{item_name}». Купи его в магазине.")
        return

    if item_id == "варн":
        count = await add_warning(
            message.chat.id, user.id, user.full_name, "Предупреждение предметом из магазина"
        )
        await add_mod_log(
            message.chat.id, user.id, user.full_name, "item_warning",
            f"Предупреждение от {message.from_user.full_name}"
        )
        await message.answer(
            f"⚠️ Жетон использован. {user.full_name} получил предупреждение: {count}/{WARNINGS_TO_BAN}."
        )
        return

    minutes = 10
    try:
        until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        await bot.restrict_chat_member(
            message.chat.id, user.id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=until,
        )
        await add_mod_log(
            message.chat.id, user.id, user.full_name, "item_mute",
            f"Мут на {minutes} минут от {message.from_user.full_name}"
        )
        await message.answer(
            f"🔇 Печать тишины использована. {user.full_name} получил мут на {minutes} минут."
        )
    except TelegramBadRequest:
        # Возвращаем предмет, если Telegram не позволил применить мут.
        await buy_item(message.from_user.id, item_id, "Печать тишины", 0)
        await message.answer("Не удалось выдать мут. Предмет возвращён в инвентарь; проверь права бота.")



async def use_mute_reduction(message: Message, bot: Bot, item_id: str):
    """Игрок использует предмет в личке, чтобы сократить собственный мут."""
    record = await get_active_mute(message.from_user.id)
    if not record:
        await message.answer("Активного мута не найдено. Подвал пока разрешает тебе говорить.")
        return

    chat_id, until_text = record
    try:
        until = datetime.fromisoformat(until_text)
        now = datetime.now(timezone.utc)
        remaining = (until - now).total_seconds()
        if remaining <= 0:
            await clear_active_mute(chat_id, message.from_user.id)
            await message.answer("Твой мут уже закончился. Можешь возвращаться в общество.")
            return

        member = await bot.get_chat_member(chat_id, message.from_user.id)
        if member.status != "restricted":
            await clear_active_mute(chat_id, message.from_user.id)
            await message.answer("В этой группе у тебя уже нет мута.")
            return

        if item_id == "чай":
            reduction = 5 * 60
            item_name = "Подвальный чай"
        elif item_id == "фонарь":
            reduction = 15 * 60
            item_name = "Фонарь смотрителя"
        else:
            reduction = remaining
            item_name = "Корона тараканьего короля"

        if not await consume_item(message.from_user.id, item_id):
            await message.answer(f"У тебя нет предмета «{item_name}». Купи его в магазине.")
            return

        new_remaining = max(0, remaining - reduction)
        if new_remaining <= 0:
            chat = await bot.get_chat(chat_id)
            permissions = chat.permissions or ChatPermissions(
                can_send_messages=True, can_send_audios=True,
                can_send_documents=True, can_send_photos=True,
                can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True,
                can_send_other_messages=True, can_add_web_page_previews=True,
            )
            await bot.restrict_chat_member(chat_id, message.from_user.id, permissions=permissions)
            await clear_active_mute(chat_id, message.from_user.id)
            await message.answer(f"👑 {item_name} использован. Мут полностью снят! Возвращайся в группу.")
        else:
            new_until = now + timedelta(seconds=new_remaining)
            await bot.restrict_chat_member(
                chat_id, message.from_user.id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=new_until,
            )
            await save_active_mute(chat_id, message.from_user.id, new_until.isoformat())
            minutes_left = max(1, int((new_remaining + 59) // 60))
            await message.answer(
                f"✨ {item_name} использован. Мут сокращён. Осталось примерно {minutes_left} мин."
            )
        await add_mod_log(
            chat_id, message.from_user.id, message.from_user.full_name,
            "mute_reduction", f"Использован предмет: {item_name}"
        )
    except (TelegramBadRequest, ValueError) as error:
        await message.answer("Не удалось изменить мут. Напиши администрации, если предмет пропал.")
        logging.warning("Mute reduction failed for user %s: %s", message.from_user.id, error)


@dp.message(Command("inventory"))
async def inventory_command(message: Message):
    items = await get_inventory(message.from_user.id)
    if not items:
        await message.answer("🎒 Инвентарь пуст. Даже пыль пока не признала тебя владельцем.")
        return
    lines = ["🎒 Твой инвентарь:"]
    for name, quantity in items:
        lines.append(f"• {name} × {quantity}")
    await message.answer("\n".join(lines))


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
        "/rank — звание и репутация\n"
        "/rep — повысить репутацию (ответом на сообщение)\n"
        "/daily — ежедневная награда\n"
        "/event — проверить активное событие\n"
        "/startevent — запустить событие (только админам)\n"
        "/shop — магазин Подвала\n"
        "/buy НАЗВАНИЕ — купить предмет\n"
        "/inventory — твои покупки\n"        "/games — мини-игры Подвала\n"
        "/achievements — твои достижения\n"
        "/top [уровень|монеты|репутация|достижения] — рейтинг участников\n"
        "/rules — правила Подвала 505\n"
        "Сократить собственный мут можно в личке с ботом: «использовать чай», «использовать фонарь» или «использовать корона».\n\n"
        "Модерация (ответь командой на сообщение участника):\n"
        "/ban — заблокировать\n"
        "/kick — удалить из группы\n"
        "/mute [минуты] — ограничить сообщения (по умолчанию 10 минут)\n"
        "/unmute — снять ограничение\n"
        "/warn — выдать предупреждение (ответом)\n"
        "/warnings — посмотреть предупреждения (ответом на сообщение или своё)\n"
        "/report — пожаловаться (ответом на сообщение)\n"
        "/reports — открытые жалобы (админам)\n"
        "/resolve НОМЕР — закрыть жалобу\n"
        "/modlog — журнал модерации (админам)\n\n"
        "Автомодерация: удаляет нарушения; на 3 предупреждениях выдаёт мут на 10 минут, на 5 — автобан."
    )


@dp.message(Command("profile"))
async def profile(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    stats = await get_stats(message.from_user.id)
    title = get_title(stats["level"])
    await message.answer(
        f"🕯 Профиль: {message.from_user.full_name}\n"
        f"Звание: {title}\n"
        f"Репутация: {stats['reputation']} ⭐\n"
        f"Уровень: {stats['level']}\n"
        f"Монеты: {stats['coins']}\n"
        f"Опыт: {stats['xp']}"
    )


def get_title(level: int) -> str:
    if level >= 30:
        return "👑 Хозяин Подвала"
    if level >= 20:
        return "🕯 Старший смотритель"
    if level >= 10:
        return "🔑 Завсегдатай"
    if level >= 5:
        return "🪑 Обитатель Подвала"
    return "📦 Новоприбывший"


@dp.message(Command("rank"))
async def rank_command(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    stats = await get_stats(message.from_user.id)
    await message.answer(
        f"🏅 Звание: {get_title(stats['level'])}\n"
        f"⭐ Репутация: {stats['reputation']}\n"
        f"Уровень: {stats['level']}"
    )


@dp.message(Command("rep"))
async def reputation_command(message: Message):
    target = replied_user(message)
    if target is None:
        await message.answer("Ответь на сообщение участника командой /rep, чтобы повысить его репутацию.")
        return
    if target.id == message.from_user.id:
        await message.answer("Сам себе репутацию не выдашь. Даже здесь есть предел наглости.")
        return
    await get_or_create_user(target.id, target.full_name)
    result = await give_reputation(message.from_user.id, message.from_user.full_name, target.id)
    if result == "already":
        await message.answer("Ты уже повышал репутацию этому участнику сегодня. Завтра бюрократия обновится.")
    else:
        stats = await get_stats(target.id)
        await message.answer(f"⭐ Репутация {target.full_name} повышена! Теперь: {stats['reputation']}.")


ACHIEVEMENTS = [
    ("первый_шаг", "🚪 Первый шаг", "Достичь 2 уровня", lambda s: s["level"] >= 2),
    ("обитатель", "🪑 Обжился", "Достичь 5 уровня", lambda s: s["level"] >= 5),
    ("завсегдатай", "🔑 Свой человек", "Достичь 10 уровня", lambda s: s["level"] >= 10),
    ("копилка", "🪙 Первая копилка", "Накопить 100 монет", lambda s: s["coins"] >= 100),
    ("богач", "💰 Подвальный магнат", "Накопить 1000 монет", lambda s: s["coins"] >= 1000),
    ("уважение", "⭐ Уважаемый", "Получить 10 репутации", lambda s: s["reputation"] >= 10),
    ("легенда", "👑 Легенда Подвала", "Получить 30 репутации", lambda s: s["reputation"] >= 30),
]


@dp.message(Command("top"))
async def top_command(message: Message, category_override=None):
    parts = (message.text or "").split(maxsplit=1)
    category = (category_override if category_override is not None else (parts[1].strip().lower() if len(parts) > 1 else "уровень"))
    aliases = {
        "уровень": "level", "уровню": "level", "опыт": "level", "xp": "level",
        "монеты": "coins", "богатство": "coins", "деньги": "coins",
        "репутация": "reputation", "репутации": "reputation",
        "достижения": "achievements", "ачивки": "achievements",
    }
    if category not in aliases:
        await message.answer(
            "🏆 Выбери рейтинг: /top уровень, /top монеты, "
            "/top репутация или /top достижения."
        )
        return

    kind = aliases[category]
    rows = await get_leaderboard("all" if kind == "achievements" else kind, 100)
    if kind == "achievements":
        ranked = []
        for user_id, name, coins, xp, level, reputation in rows:
            stats = {"coins": coins, "xp": xp, "level": level, "reputation": reputation}
            count = sum(1 for _, _, _, condition in ACHIEVEMENTS if condition(stats))
            ranked.append((count, user_id, name, coins, xp, level, reputation))
        ranked.sort(key=lambda row: (row[0], row[5], row[4], row[6], row[3]), reverse=True)
        title = "🏆 ТОП по достижениям"
        value_label = "достиж."
    else:
        title, value_label = {
            "level": ("🎖 ТОП по уровню", "ур."),
            "coins": ("🪙 ТОП по богатству", "монет"),
            "reputation": ("⭐ ТОП по репутации", "реп."),
        }[kind]
        ranked = [
            ((level if kind == "level" else coins if kind == "coins" else reputation),
             user_id, name, coins, xp, level, reputation)
            for user_id, name, coins, xp, level, reputation in rows
        ]

    if not ranked:
        await message.answer("Пока рейтинг пуст. Подвал ждёт первых жильцов.")
        return

    lines = [title, ""]
    medals = ("🥇", "🥈", "🥉")
    for position, row in enumerate(ranked[:10], start=1):
        value, user_id, name, coins, xp, level, reputation = row
        medal = medals[position - 1] if position <= 3 else f"{position}."
        lines.append(f"{medal} {name} — {value} {value_label}")
    lines.append("")
    lines.append(f"Всего участников в рейтинге: {len(ranked)}")
    await message.answer("\n".join(lines))


@dp.message(Command("achievements"))
async def achievements_command(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    stats = await get_stats(message.from_user.id)
    unlocked = 0
    lines = ["🏆 Достижения Подвала 505", ""]
    for key, title, description, condition in ACHIEVEMENTS:
        done = condition(stats)
        if done:
            unlocked += 1
        mark = "✅" if done else "🔒"
        lines.append(f"{mark} {title} — {description}")
    lines.append("")
    lines.append(f"Открыто: {unlocked}/{len(ACHIEVEMENTS)}")
    await message.answer("\n".join(lines))


@dp.message(Command("games"))
async def games_command(message: Message):
    await message.answer(
        "🎮 Мини-игры Подвала 505\\n\\n"
        "/coinflip орёл или /coinflip решка — подбросить монету. Победа: +10 🪙\\n"
        "/guess число — угадай число от 1 до 5. Победа: +20 🪙 и +10 XP\\n"
        "/rps камень, /rps ножницы или /rps бумага — сыграть со смотрителем. "
        "Победа: +8 🪙, ничья: +3 🪙.\\n\\n"
        "Игры бесплатные: монеты на кон не ставятся."
    )


@dp.message(Command("coinflip"))
async def coinflip_command(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    parts = (message.text or "").split(maxsplit=1)
    choice = parts[1].strip().lower() if len(parts) > 1 else ""
    aliases = {"орел": "орёл", "орёл": "орёл", "решка": "решка"}
    choice = aliases.get(choice, choice)
    if choice not in ("орёл", "решка"):
        await message.answer("Выбери сторону: /coinflip орёл или /coinflip решка")
        return
    result = random.choice(("орёл", "решка"))
    if choice == result:
        await award_minigame(message.from_user.id, coins=10)
        await message.answer(f"🪙 Выпало: {result}! Ты угадал и получил +10 монет.")
    else:
        await message.answer(f"🪙 Выпало: {result}. Не угадал. Монета сегодня явно на чьей-то зарплате.")


@dp.message(Command("guess"))
async def guess_command(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("Укажи число от 1 до 5. Например: /guess 3")
        return
    choice = int(parts[1].strip())
    if not 1 <= choice <= 5:
        await message.answer("Число должно быть от 1 до 5.")
        return
    secret = random.randint(1, 5)
    if choice == secret:
        result = await award_minigame(message.from_user.id, coins=20, xp=10)
        extra = f"\\n⬆️ Новый уровень: {result['level']}!" if result and result["level_up"] else ""
        await message.answer(f"🎯 Верно! Загаданное число — {secret}. Награда: +20 🪙 и +10 XP.{extra}")
    else:
        await message.answer(f"Мимо! Я загадал число {secret}. Попробуй ещё раз.")


@dp.message(Command("rps"))
async def rps_command(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.full_name)
    parts = (message.text or "").split(maxsplit=1)
    choice = parts[1].strip().lower() if len(parts) > 1 else ""
    aliases = {"камень": "камень", "ножницы": "ножницы", "бумага": "бумага"}
    choice = aliases.get(choice, choice)
    if choice not in aliases:
        await message.answer("Выбери: /rps камень, /rps ножницы или /rps бумага")
        return
    bot_choice = random.choice(("камень", "ножницы", "бумага"))
    beats = {"камень": "ножницы", "ножницы": "бумага", "бумага": "камень"}
    if choice == bot_choice:
        await award_minigame(message.from_user.id, coins=3)
        outcome = "Ничья. Держи +3 монеты за отсутствие кровопролития."
    elif beats[choice] == bot_choice:
        await award_minigame(message.from_user.id, coins=8)
        outcome = "Ты победил! Награда: +8 монет."
    else:
        outcome = "Я победил. Монеты остаются в казне Подвала."
    await message.answer(f"✊ Ты: {choice}\\n🤖 Я: {bot_choice}\\n{outcome}")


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
        await add_mod_log(message.chat.id, user.id, user.full_name, "ban", "Бан командой администратора")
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
        await add_mod_log(message.chat.id, user.id, user.full_name, "kick", "Удалён командой администратора")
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
    permissions = ChatPermissions(can_send_messages=False)
    try:
        await bot.restrict_chat_member(
            message.chat.id, user.id, permissions=permissions, until_date=until
        )
        await save_active_mute(message.chat.id, user.id, until.isoformat())
        await add_mod_log(message.chat.id, user.id, user.full_name, "mute", f"Мут на {minutes} минут")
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
        await clear_active_mute(message.chat.id, user.id)
        await add_mod_log(message.chat.id, user.id, user.full_name, "unmute", "Мут снят администратором")
        await message.answer(f"🔊 {user.full_name} снова может говорить. Постарайся не зря.")
    except TelegramBadRequest:
        await message.answer("Не получилось снять мут. Проверь права бота и статус цели.")


@dp.message(Command("warn"))
async def warn_member(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    user = replied_user(message)
    if user is None:
        await message.answer("Ответь командой /warn на сообщение участника.")
        return
    try:
        target = await bot.get_chat_member(message.chat.id, user.id)
        if target.status in ("creator", "administrator"):
            await message.answer("Администраторов предупреждать через бота нельзя.")
            return
    except TelegramBadRequest:
        await message.answer("Не удалось проверить участника.")
        return
    count = await add_warning(
        message.chat.id, user.id, user.full_name, "Предупреждение от администратора"
    )
    await add_mod_log(message.chat.id, user.id, user.full_name, "manual_warning", "Предупреждение от администратора")
    await message.answer(
        f"⚠️ {user.full_name} получил предупреждение. Всего: {count}/{WARNINGS_TO_BAN}. "
        "На третьем — мут, на пятом — автобан при следующем нарушении."
    )


@dp.message(Command("warnings"))
async def warnings_command(message: Message, bot: Bot):
    user = replied_user(message)
    target_user = user or message.from_user
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("Счётчик предупреждений доступен в группе.")
        return
    count = await get_warning_count(message.chat.id, target_user.id)
    await message.answer(f"⚠️ Предупреждения {target_user.full_name}: {count}/{WARNINGS_TO_BAN}.")


@dp.message(Command("report"))
async def report_command(message: Message):
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("Жалобы можно отправлять только в группе.")
        return
    target = replied_user(message)
    if target is None:
        await message.answer("Ответь командой /report на сообщение, на которое жалуешься.")
        return
    if target.id == message.from_user.id:
        await message.answer("Жаловаться на самого себя — это уже отдельный уровень.")
        return
    report_id = await create_report(
        message.chat.id, message.from_user.id, message.from_user.full_name,
        target.id, target.full_name, message.reply_to_message.text or message.reply_to_message.caption or "[сообщение без текста]"
    )
    await message.answer(f"📨 Жалоба №{report_id} передана администрации. Решение принимает человек, не подвальная крыса.")


@dp.message(Command("reports"))
async def reports_command(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    reports = await get_open_reports(message.chat.id)
    if not reports:
        await message.answer("📭 Открытых жалоб нет. Подвал подозрительно спокоен.")
        return
    lines = ["📨 Открытые жалобы:"]
    for report_id, reporter, target, body, created_at in reports:
        lines.append(f"№{report_id}: {reporter} → {target}\nТекст: {body[:250]}")
    await message.answer("\n\n".join(lines))


@dp.message(Command("resolve"))
async def resolve_command(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Укажи номер жалобы: /resolve 12")
        return
    report_id = int(parts[1])
    if await resolve_report(message.chat.id, report_id):
        await message.answer(f"✅ Жалоба №{report_id} закрыта.")
    else:
        await message.answer("Не нашёл открытую жалобу с таким номером.")


@dp.message(Command("modlog"))
async def modlog_command(message: Message, bot: Bot):
    if not await sender_is_admin(message, bot):
        return
    rows = await get_recent_mod_log(message.chat.id)
    if not rows:
        await message.answer("📘 Журнал пока пуст.")
        return
    labels = {
        "warning": "Предупреждение",
        "manual_warning": "Предупреждение админа",
        "automute": "Автомут",
        "autoban": "Автобан",
        "ban": "Бан",
        "kick": "Кик",
        "mute": "Мут",
        "unmute": "Размут",
    }
    lines = ["📘 Последние действия модерации:"]
    for name, action, reason, created_at in rows:
        lines.append(f"• {labels.get(action, action)}: {name} — {reason} ({created_at[:16]})")
    await message.answer("\n".join(lines))


@dp.message(F.new_chat_members)
async def welcome_new_members(message: Message):
    for member in message.new_chat_members:
        await message.answer(
            f"Здравствуй, {member.full_name}. Добро пожаловать в Подвал 505. "
            "Выход там же, где и здравый смысл — где-то потерялся."
        )


RULES = """📜 ПРАВИЛА ПОДВАЛА 505

1. Уважай участников. Даже если здравый смысл уже покинул помещение.
2. Запрещены травля, угрозы и целенаправленные оскорбления.
3. Не превращай чат в пулемёт из одинаковых сообщений.
4. Ссылки и реклама — только с разрешения администрации.
5. Не публикуй чужие личные данные.
6. Споры разрешены. Война за последний кусок виртуального хлеба — нет.
7. Администраторы следят за порядком, но не являются волшебниками.
8. Бот может шутить, но не заменяет скорую помощь, юриста и здравый смысл.
9. Если нарушил — признай, исправься и не устраивай цирк с конями.
10. Главное правило: Подвал 505 — место для общения, а не для охоты друг на друга.

Нарушения могут привести к удалению сообщения, предупреждению или муту.
"""

REPLIES = {
    "привет": [
        "Приветствую. Ты вошёл в Подвал 505 добровольно? Смелое решение.",
        "Здравствуй, двуногий источник уведомлений. Чем обязан?",
        "Привет. Атмосфера сегодня нормальная: слегка пахнет апокалипсисом."
    ],
    "как дела": [
        "Стабильно плохо, но по расписанию. А у тебя?",
        "Системы работают, стены стоят, тараканы платят аренду. Всё прекрасно.",
        "Живу. Хотя слово «живу» здесь требует юридической проверки."
    ],
    "спасибо": [
        "Не благодари. Я просто выполняю свою маленькую цифровую повинность.",
        "Пожалуйста. Чек за моральную поддержку отправлю голубем.",
        "Обращайся. Я всё равно здесь прикован к розетке."
    ],
    "кто ты": [
        "Я — Подвал 505. Местный голос из коробки, где даже эхо прописано.",
        "Цифровой смотритель этого заведения. Зарплата — ноль, полномочия — сомнительные.",
    ],
    "правила": [
        "Правила? Напиши /rules. Там всё официально, насколько это возможно в подвале.",
        "У нас есть правила. Даже у хаоса должна быть инструкция."
    ],
    "помоги": [
        "Опиши проблему. Постараюсь помочь, пока потолок не попросил политического убежища.",
        "Слушаю. Только если проблема в смысле жизни — талончик выдают у третьей трубы."
    ],
}

DEFAULT_REPLIES = [
    "Интересная мысль. Я бы записал, но у меня вместо блокнота подозрительная вентиляция.",
    "Продолжай. Подвал внимательно слушает и делает вид, что понимает.",
    "Мой внутренний совет директоров из трёх тараканов пока не пришёл к единому мнению.",
    "Звучит убедительно. Особенно для помещения без окон.",
    "Я бы ответил серьёзно, но серьёзность сегодня не вышла на смену.",
    "Принято к рассмотрению. Рассмотрение будет проходить в тёмной комнате.",
    "Это сообщение изменило мою жизнь. Правда, до этого у меня её почти не было.",
    "Можешь рассказать подробнее. Любопытство — единственная вентиляция, которая у нас работает."
]


@dp.message(Command("rules"))
async def rules_command(message: Message):
    await message.answer(RULES)


@dp.message(F.text)
async def talk_to_bot(message: Message, bot: Bot):
    if message.from_user is None or message.from_user.is_bot:
        return

    text = message.text.strip()
    if not text or text.startswith("/"):
        return

    if message.chat.type in ("group", "supergroup"):
        await maybe_start_event(message)

    # Использование предметов для сокращения собственного мута — только в личке.
    command_text = text.lower().strip()
    if message.chat.type == "private" and command_text.startswith("использовать "):
        item_id = command_text.replace("использовать ", "", 1).strip()
        if item_id in ("чай", "фонарь", "корона"):
            await use_mute_reduction(message, bot, item_id)
        else:
            await message.answer("Можно использовать: чай, фонарь или корона. Например: использовать чай")
        return

    # Обычные текстовые команды без слэша.
    if command_text == "-варн":
        await use_item_command(message, bot, "варн")
        return
    if command_text == "-мут":
        await use_item_command(message, bot, "мут")
        return

    if command_text in ("топ", "рейтинг", "лидеры") or command_text.startswith(("топ ", "рейтинг ", "лидеры ")):
        suffix = command_text.split(maxsplit=1)[1] if " " in command_text else ""
        await top_command(message, suffix.lower() if suffix else "уровень")
        return

    if command_text in ("достижения", "мои достижения"):
        await achievements_command(message)
        return

    if command_text in ("игры", "мини-игры", "мини игры"):
        await games_command(message)
        return
    if command_text in ("орёл", "орел", "решка") or command_text.startswith("монетка "):
        choice = command_text if command_text in ("орёл", "орел", "решка") else text.split(maxsplit=1)[1]
        message.text = "/coinflip " + choice
        await coinflip_command(message)
        return
    if command_text.startswith("угадай ") or command_text.startswith("число "):
        message.text = "/guess " + text.split(maxsplit=1)[1]
        await guess_command(message)
        return
    if command_text in ("камень", "ножницы", "бумага") or command_text.startswith(("камень ", "ножницы ", "бумага ")):
        choice = next((word for word in ("камень", "ножницы", "бумага") if command_text.startswith(word)), command_text)
        message.text = "/rps " + choice
        await rps_command(message)
        return

    if command_text in ("профиль", "мой профиль"):
        await profile(message)
        return
    if command_text in ("звание", "мой ранг", "ранг"):
        await rank_command(message)
        return
    if command_text in ("репутация", "дать репутацию", "похвалить", "+"):
        await reputation_command(message)
        return

    if command_text in ("правила", "правила группы"):
        await message.answer(RULES)
        return
    if command_text in ("магазин", "лавка"):
        await shop_command(message)
        return
    if command_text in ("инвентарь", "мои вещи", "мои покупки"):
        await inventory_command(message)
        return
    if command_text.startswith("купить "):
        message.text = "/buy " + text[7:].strip()
        await buy_command(message)
        return
    if command_text in ("помощь", "команды"):
        await help_command(message)
        return
    if command_text in ("предупреждение", "варн"):
        await warn_member(message, bot)
        return
    if command_text in ("жалоба", "пожаловаться"):
        await report_command(message)
        return
    if command_text in ("жалобы", "открытые жалобы"):
        await reports_command(message, bot)
        return
    if command_text in ("журнал", "журнал модерации"):
        await modlog_command(message, bot)
        return
    if command_text in ("предупреждения", "сколько предупреждений"):
        await warnings_command(message, bot)
        return
    if command_text in ("бан", "забанить"):
        await ban_member(message, bot)
        return
    if command_text in ("кик", "выгнать"):
        await kick_member(message, bot)
        return
    if command_text in ("размут", "снять мут", "размьют"):
        await unmute_member(message, bot)
        return
    if command_text == "мут" or command_text.startswith("мут "):
        # Поддерживаем «мут» и «мут 15» в ответ на сообщение участника.
        message.text = "/mute" + text[3:]
        await mute_member(message, bot)
        return

    if message.chat.type in ("group", "supergroup"):
        await moderate_message(message, bot)
        if violation_reason(message):
            return
        await get_or_create_user(message.from_user.id, message.from_user.full_name)
        await award_activity(message.from_user.id, message.from_user.full_name)

    if message.chat.type == "private":
        # В личном чате каждое сообщение адресовано боту.
        prompt = text
    elif message.chat.type in ("group", "supergroup"):
        # В группе отвечаем только когда участник явно зовёт бота:
        # упоминает @PoDvAL505_bot, отвечает на сообщение бота
        # или начинает сообщение со слова «бот» / «подвал».
        bot_username = "podval505_bot"
        mentioned = bool(re.search(r"@"+re.escape(bot_username)+r"\\b", text, re.IGNORECASE))
        replied_to_bot = bool(
            message.reply_to_message
            and message.reply_to_message.from_user
            and message.reply_to_message.from_user.is_bot
        )
        call_match = re.match(r"^\\s*(бот|подвал)\\b[,:!?.\\s-]*", text, re.IGNORECASE)
        if not (mentioned or replied_to_bot or call_match):
            return
        prompt = text
        if call_match:
            prompt = text[call_match.end():].strip()
        prompt = re.sub(r"@"+re.escape(bot_username)+r"\\b", "", prompt, flags=re.IGNORECASE).strip()
        if not prompt and replied_to_bot:
            prompt = text
    else:
        return

    if not prompt:
        await message.reply("Звал? Я здесь. Только не говори, что опять потолок заговорил.")
        return

    lowered = prompt.lower()
    for keyword, answers in REPLIES.items():
        if keyword in lowered:
            await message.reply(random.choice(answers))
            return

    await message.reply(random.choice(DEFAULT_REPLIES))


@dp.message(F.chat.type.in_({"group", "supergroup"}))
async def auto_moderation(message: Message, bot: Bot):
    await moderate_message(message, bot)


async def main():
    logging.basicConfig(level=logging.INFO)
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN. Добавь токен в переменные окружения хостинга.")
    await init_db()
    await init_events()
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
