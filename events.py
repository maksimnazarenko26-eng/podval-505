import random
import time
from datetime import datetime, timedelta, timezone

import aiosqlite
from aiogram import Router, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery

DB_PATH = "podval505.db"
router = Router()
EVENT_COOLDOWN = 45 * 60
EVENT_CHANCE = 1 / 55
EVENT_DURATION = 4 * 60

EVENTS = [
    {
        "kind": "scavenge",
        "title": "📦 СТРАННЫЙ ЯЩИК",
        "body": "В коридоре обнаружен ящик. Изнутри доносится подозрительное шуршание. Кто рискнёт открыть?",
        "buttons": [("Открыть ящик", "open")],
    },
    {
        "kind": "reactor",
        "title": "☢️ АВАРИЯ В КОТЕЛЬНОЙ",
        "body": "Температура растёт. Нужно срочно выбрать, что делать с древним котлом.",
        "buttons": [("🔧 Чинить", "fix"), ("🧊 Охладить", "cool"), ("🏃 Убежать", "run")],
    },
    {
        "kind": "rat",
        "title": "🐀 КОРОЛЬ ТАРАКАНОВ",
        "body": "Тараканий король требует дань. Участники могут попытаться договориться или прогнать его.",
        "buttons": [("🪙 Дать монету", "pay"), ("🪰 Отвлечь", "distract"), ("⚔️ Прогнать", "fight")],
    },
    {
        "kind": "signal",
        "title": "📻 СИГНАЛ ИЗ СТЕНЫ",
        "body": "Из вентиляции доносится сигнал. Выберите частоту, пока стена не начала отвечать.",
        "buttons": [("📡 505", "505"), ("📡 404", "404"), ("📡 000", "000")],
    },
]

async def init_events():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS random_events (
                chat_id INTEGER PRIMARY KEY,
                event_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                ends_at TEXT NOT NULL,
                started_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS event_participants (
                chat_id INTEGER NOT NULL,
                event_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                choice TEXT NOT NULL,
                reward INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id, event_id, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS event_cooldowns (
                chat_id INTEGER PRIMARY KEY,
                last_started TEXT NOT NULL
            )
        """)
        await db.commit()

def _keyboard(event_id, event):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"evt:{event_id}:{choice}")]
        for label, choice in event["buttons"]
    ])

async def _active(chat_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT event_id, kind, ends_at FROM random_events WHERE chat_id = ?", (chat_id,)
        )
        row = await cur.fetchone()
    if not row:
        return None
    try:
        if datetime.fromisoformat(row[2]) <= datetime.now(timezone.utc):
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute("DELETE FROM random_events WHERE chat_id = ?", (chat_id,))
                await db.commit()
            return None
    except ValueError:
        return None
    return row

async def maybe_start_event(message: Message):
    if message.from_user is None:
        return
    active = await _active(message.chat.id)
    if active:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT last_started FROM event_cooldowns WHERE chat_id = ?", (message.chat.id,)
        )
        row = await cur.fetchone()
        if row:
            try:
                elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(row[0])).total_seconds()
                if elapsed < EVENT_COOLDOWN:
                    return
            except ValueError:
                pass
        if random.random() > EVENT_CHANCE:
            return
        event = random.choice(EVENTS)
        event_id = f"{int(time.time())}-{random.randint(1000,9999)}"
        now = datetime.now(timezone.utc)
        ends = now + timedelta(seconds=EVENT_DURATION)
        await db.execute(
            "INSERT OR REPLACE INTO random_events(chat_id,event_id,kind,ends_at,started_at) VALUES(?,?,?,?,?)",
            (message.chat.id, event_id, event["kind"], ends.isoformat(), now.isoformat())
        )
        await db.execute(
            "INSERT OR REPLACE INTO event_cooldowns(chat_id,last_started) VALUES(?,?)",
            (message.chat.id, now.isoformat())
        )
        await db.commit()
    await message.answer(
        f"🎲 СЛУЧАЙНОЕ СОБЫТИЕ В ПОДВАЛЕ 505\n\n{event['title']}\n{event['body']}\n\n"
        f"⏳ На участие есть 4 минуты. Каждый участник может сделать один ход. Награда — монеты и опыт.",
        reply_markup=_keyboard(event_id, event)
    )

@router.message(F.text == "/event")
async def event_status(message: Message):
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("События происходят только в групповом Подвале.")
        return
    active = await _active(message.chat.id)
    if not active:
        await message.answer("Сейчас тихо. Подозрительно тихо. Событие появится случайным образом.")
        return
    event_id, kind, ends_at = active
    event = next((x for x in EVENTS if x["kind"] == kind), None)
    if not event:
        await message.answer("Событие уже исчезло в вентиляции.")
        return
    left = max(0, int((datetime.fromisoformat(ends_at) - datetime.now(timezone.utc)).total_seconds()))
    await message.answer(
        f"{event['title']}\n{event['body']}\n\nОсталось: {left // 60} мин. {left % 60} сек.",
        reply_markup=_keyboard(event_id, event)
    )

@router.callback_query(F.data.startswith("evt:"))
async def event_choice(callback: CallbackQuery):
    if callback.message is None or callback.from_user is None:
        await callback.answer()
        return
    try:
        _, event_id, choice = callback.data.split(":", 2)
    except ValueError:
        await callback.answer("Неверный выбор.", show_alert=True)
        return
    active = await _active(callback.message.chat.id)
    if not active or active[0] != event_id:
        await callback.answer("Событие уже закончилось. Даже тараканы ушли домой.", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT 1 FROM event_participants WHERE chat_id=? AND event_id=? AND user_id=?",
            (callback.message.chat.id, event_id, callback.from_user.id)
        )
        if await cur.fetchone():
            await callback.answer("Ты уже сделал ход в этом событии.", show_alert=True)
            return

        kind = active[1]
        if kind == "scavenge":
            coins = random.randint(8, 25)
            xp = random.randint(3, 8)
            outcome = random.choice(["Внутри оказались монеты и записка от бывшего смотрителя.", "На тебя посмотрел маленький таракан в каске.", "Ты нашёл тайник, который официально не существовал."])
        elif kind == "reactor":
            coins = 18 if choice in ("fix", "cool") else 4
            xp = 10 if choice in ("fix", "cool") else 2
            outcome = {"fix":"Ты починил котёл. Он недовольно, но работает.","cool":"Котёл остыл. Подвал временно не сварился.","run":"Ты спасся. Котёл осудил тебя молча."}[choice]
        elif kind == "rat":
            coins = {"pay":5,"distract":22,"fight":12}.get(choice, 5)
            xp = {"pay":2,"distract":10,"fight":7}.get(choice, 2)
            outcome = {"pay":"Король принял дань и выдал подозрительную квитанцию.","distract":"Ты отвлёк короля и вынес часть его запасов.","fight":"Король отступил, но записал твоё имя в список неприятных двуногих."}.get(choice, "Сделано.")
        else:
            coins = {"505":20,"404":10,"000":3}.get(choice, 3)
            xp = {"505":10,"404":5,"000":1}.get(choice, 1)
            outcome = {"505":"Сигнал оказался сообщением от самого Подвала.","404":"Ты услышал координаты несуществующей комнаты.","000":"В ответ кто-то тихо произнёс твоё имя."}.get(choice, "Сигнал затих.")
        await db.execute(
            "INSERT INTO event_participants(chat_id,event_id,user_id,choice,reward) VALUES(?,?,?,?,?)",
            (callback.message.chat.id, event_id, callback.from_user.id, choice, coins)
        )
        await db.execute(
            "INSERT OR IGNORE INTO users(user_id,name) VALUES(?,?)",
            (callback.from_user.id, callback.from_user.full_name)
        )
        await db.execute(
            "UPDATE users SET name=?, coins=coins+?, xp=xp+?, level=(xp+?) / 100 + 1 WHERE user_id=?",
            (callback.from_user.full_name, coins, xp, xp, callback.from_user.id)
        )
        await db.commit()
    await callback.answer("Ход принят!")
    await callback.message.answer(
        f"🎭 {callback.from_user.full_name}: {outcome}\n"
        f"Награда: +{coins} 🪙 и +{xp} опыта."
    )
