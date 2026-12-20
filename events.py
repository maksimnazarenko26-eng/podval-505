import random
import time
from datetime import datetime, timedelta, timezone

import aiosqlite
from aiogram import Router, F, Bot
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
        await db.execute("""
            CREATE TABLE IF NOT EXISTS event_results (
                chat_id INTEGER NOT NULL,
                event_id TEXT NOT NULL,
                result_text TEXT NOT NULL,
                PRIMARY KEY(chat_id, event_id)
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

async def start_manual_event(message: Message, bot: Bot):
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("События можно запускать только в группе.")
        return
    if message.from_user is None:
        return
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if member.status not in ("creator", "administrator"):
        await message.answer("Запускать события могут только администраторы.")
        return
    active = await _active(message.chat.id)
    if active:
        await message.answer("Событие уже идёт. Сначала пусть Подвал переживёт это.")
        return
    event = random.choice(EVENTS)
    event_id = f"{int(time.time())}-{random.randint(1000,9999)}"
    now = datetime.now(timezone.utc)
    ends = now + timedelta(seconds=EVENT_DURATION)
    async with aiosqlite.connect(DB_PATH) as db:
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
        f"🛠 АДМИНИСТРАТОР ЗАПУСТИЛ СОБЫТИЕ\n\n{event['title']}\n{event['body']}\n\n"
        "⏳ На участие есть 4 минуты. Каждый участник может сделать один ход.",
        reply_markup=_keyboard(event_id, event)
    )


@router.message(F.text == "/startevent")
async def startevent_command(message: Message, bot: Bot):
    await start_manual_event(message, bot)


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
            "SELECT result_text FROM event_results WHERE chat_id=? AND event_id=?",
            (callback.message.chat.id, event_id)
        )
        resolved = await cur.fetchone()
        if resolved:
            await callback.answer("Общее решение уже принято. Поздно, совет тараканов проголосовал.", show_alert=True)
            return
        cur = await db.execute(
            "SELECT 1 FROM event_participants WHERE chat_id=? AND event_id=? AND user_id=?",
            (callback.message.chat.id, event_id, callback.from_user.id)
        )
        if await cur.fetchone():
            await callback.answer("Ты уже сделал ход в этом событии.", show_alert=True)
            return

        kind = active[1]
        penalty = 0
        if kind == "scavenge":
            if random.random() < 0.25:
                coins = -random.randint(5, 12)
                xp = random.randint(1, 3)
                penalty = -coins
                outcome = "Ящик оказался ловушкой! Изнутри выскочил пружинный таракан и утащил часть твоих монет."
            else:
                coins = random.randint(8, 25)
                xp = random.randint(3, 8)
                outcome = random.choice(["Внутри оказались монеты и записка от бывшего смотрителя.", "На тебя посмотрел маленький таракан в каске.", "Ты нашёл тайник, который официально не существовал."])
        elif kind == "reactor":
            if choice == "run":
                coins, xp = -5, 2
                penalty = 5
                outcome = "Ты убежал, но по дороге уронил 5 монет. Котёл осудил тебя молча."
            else:
                coins, xp = 18, 10
                outcome = "Ты починил котёл. Подвал спасён, а котёл теперь должен тебе уважение."
        elif kind == "rat":
            if choice == "pay":
                coins, xp = -5, 2
                penalty = 5
                outcome = "Король принял дань. Пять монет официально стали налогом на существование."
            elif choice == "distract":
                coins, xp = 22, 10
                outcome = "Ты отвлёк короля и вынес часть его запасов."
            else:
                if random.random() < 0.35:
                    coins, xp = -10, 3
                    penalty = 10
                    outcome = "Король оказался сильнее. Он забрал 10 монет и назначил тебя почётным пугалом."
                else:
                    coins, xp = 12, 7
                    outcome = "Король отступил, но записал твоё имя в список неприятных двуногих."
        else:
            if choice == "505":
                coins, xp = 20, 10
                outcome = "Сигнал оказался сообщением от самого Подвала."
            elif choice == "404":
                coins, xp = 10, 5
                outcome = "Ты услышал координаты несуществующей комнаты."
            else:
                coins, xp = -8, 1
                penalty = 8
                outcome = "Частота 000 была ошибкой. Из стены высунулась рука и забрала 8 монет."
        await db.execute(
            "INSERT OR IGNORE INTO users(user_id,name,coins,xp,level) VALUES(?,?,0,0,1)",
            (callback.from_user.id, callback.from_user.full_name)
        )
        if coins < 0:
            await db.execute(
                "UPDATE users SET name=?, coins=MAX(0, coins+?), xp=xp+?, level=(xp+?) / 100 + 1 WHERE user_id=?",
                (callback.from_user.full_name, coins, xp, xp, callback.from_user.id)
            )
        else:
            await db.execute(
                "UPDATE users SET name=?, coins=coins+?, xp=xp+?, level=(xp+?) / 100 + 1 WHERE user_id=?",
                (callback.from_user.full_name, coins, xp, xp, callback.from_user.id)
            )
        await db.execute(
            "INSERT INTO event_participants(chat_id,event_id,user_id,choice,reward) VALUES(?,?,?,?,?)",
            (callback.message.chat.id, event_id, callback.from_user.id, choice, coins)
        )
        # После трёх участников Подвал подводит общий итог по большинству голосов.
        cur = await db.execute(
            "SELECT COUNT(*) FROM event_participants WHERE chat_id=? AND event_id=?",
            (callback.message.chat.id, event_id)
        )
        participant_count = (await cur.fetchone())[0]
        group_result = None
        if participant_count >= 3:
            cur = await db.execute(
                "SELECT choice, COUNT(*) AS votes FROM event_participants "
                "WHERE chat_id=? AND event_id=? GROUP BY choice ORDER BY votes DESC",
                (callback.message.chat.id, event_id)
            )
            vote_rows = await cur.fetchall()
            highest = max(row[1] for row in vote_rows)
            winners = [row[0] for row in vote_rows if row[1] == highest]
            winning_choice = random.choice(winners)
            good_choices = {
                "scavenge": {"open"},
                "reactor": {"fix", "cool"},
                "rat": {"distract", "fight"},
                "signal": {"505", "404"},
            }
            if winning_choice in good_choices.get(kind, set()):
                group_result = "🏆 Большинство помогло Подвалу! Все участники события получают бонус: +10 🪙 и +5 опыта."
                bonus_coins, bonus_xp = 10, 5
            else:
                group_result = "☠️ Большинство выбрало неудачный путь. Каждый участник события теряет 3 🪙."
                bonus_coins, bonus_xp = -3, 0
            cur = await db.execute(
                "SELECT user_id FROM event_participants WHERE chat_id=? AND event_id=?",
                (callback.message.chat.id, event_id)
            )
            participant_ids = await cur.fetchall()
            for (participant_id,) in participant_ids:
                await db.execute(
                    "UPDATE users SET coins=MAX(0, coins+?), xp=xp+?, level=(xp+?) / 100 + 1 WHERE user_id=?",
                    (bonus_coins, bonus_xp, bonus_xp, participant_id)
                )
            await db.execute(
                "INSERT INTO event_results(chat_id,event_id,result_text) VALUES(?,?,?)",
                (callback.message.chat.id, event_id, group_result)
            )
        await db.commit()
    await callback.answer("Ход принят!")
    result_text = f"🎭 {callback.from_user.full_name}: {outcome}\n"
    if penalty:
        result_text += f"Потеря: {penalty} 🪙. Опыт: +{xp}."
    else:
        result_text += f"Награда: +{coins} 🪙 и +{xp} опыта."
    await callback.message.answer(result_text)
    if group_result:
        await callback.message.answer(
            f"📊 ОБЩИЙ ИТОГ СОБЫТИЯ\nУчастников: {participant_count}\n{group_result}"
        )
