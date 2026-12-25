import aiosqlite
from datetime import datetime, timezone

DB_PATH = "podval505.db"


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                coins INTEGER NOT NULL DEFAULT 0,
                xp INTEGER NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 1
            )
        """)
        columns = await db.execute("PRAGMA table_info(users)")
        column_names = {row[1] for row in await columns.fetchall()}
        if "last_daily" not in column_names:
            await db.execute("ALTER TABLE users ADD COLUMN last_daily TEXT")
        if "last_activity" not in column_names:
            await db.execute("ALTER TABLE users ADD COLUMN last_activity TEXT")
        if "reputation" not in column_names:
            await db.execute("ALTER TABLE users ADD COLUMN reputation INTEGER NOT NULL DEFAULT 0")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS reputation_votes (
                giver_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                vote_date TEXT NOT NULL,
                PRIMARY KEY (giver_id, target_id, vote_date)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                user_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                item_name TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (user_id, item_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_warnings (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                reporter_id INTEGER NOT NULL,
                reporter_name TEXT NOT NULL,
                target_id INTEGER NOT NULL,
                target_name TEXT NOT NULL,
                message_text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS active_mutes (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                until_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        await db.commit()


async def get_or_create_user(user_id: int, name: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id, name) VALUES (?, ?)",
            (user_id, name),
        )
        await db.execute(
            "UPDATE users SET name = ? WHERE user_id = ?",
            (name, user_id),
        )
        await db.commit()


async def get_stats(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT coins, xp, level, reputation FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
    if row is None:
        return {"coins": 0, "xp": 0, "level": 1, "reputation": 0}
    return {"coins": row[0], "xp": row[1], "level": row[2], "reputation": row[3]}


async def claim_daily(user_id: int):
    today = datetime.now(timezone.utc).date().isoformat()
    coins_reward = 25
    xp_reward = 10

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "SELECT last_daily, coins, xp FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()

        if row is None:
            await db.rollback()
            return {"claimed": False, "reason": "no_user"}

        last_daily, coins, xp = row
        if last_daily == today:
            await db.rollback()
            return {"claimed": False, "reason": "already_claimed"}

        new_xp = xp + xp_reward
        new_level = new_xp // 100 + 1
        await db.execute(
            """
            UPDATE users
            SET coins = coins + ?, xp = ?, level = ?, last_daily = ?
            WHERE user_id = ?
            """,
            (coins_reward, new_xp, new_level, today, user_id),
        )
        await db.commit()

    return {
        "claimed": True,
        "coins": coins_reward,
        "xp": xp_reward,
        "level": new_level,
        "level_up": new_level > (xp // 100 + 1),
    }


async def give_reputation(giver_id: int, giver_name: str, target_id: int):
    """Один участник может повысить репутацию другому один раз в день."""
    today = datetime.now(timezone.utc).date().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "SELECT 1 FROM reputation_votes WHERE giver_id = ? AND target_id = ? AND vote_date = ?",
            (giver_id, target_id, today),
        )
        if await cursor.fetchone():
            await db.rollback()
            return "already"
        await db.execute(
            "INSERT INTO reputation_votes (giver_id, target_id, vote_date) VALUES (?, ?, ?)",
            (giver_id, target_id, today),
        )
        await db.execute(
            "UPDATE users SET reputation = reputation + 1 WHERE user_id = ?",
            (target_id,),
        )
        await db.commit()
        return "ok"


async def add_warning(chat_id: int, user_id: int, name: str, reason: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO moderation_warnings (chat_id, user_id, name, count)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(chat_id, user_id)
            DO UPDATE SET name = excluded.name, count = count + 1
        """, (chat_id, user_id, name))
        cursor = await db.execute(
            "SELECT count FROM moderation_warnings WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        count = (await cursor.fetchone())[0]
        await db.execute("""
            INSERT INTO moderation_log (chat_id, user_id, name, action, reason, created_at)
            VALUES (?, ?, ?, 'warning', ?, ?)
        """, (chat_id, user_id, name, reason, datetime.now(timezone.utc).isoformat()))
        await db.commit()
        return count


async def get_warning_count(chat_id: int, user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT count FROM moderation_warnings WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        return row[0] if row else 0


async def add_mod_log(chat_id: int, user_id: int, name: str, action: str, reason: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO moderation_log (chat_id, user_id, name, action, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (chat_id, user_id, name, action, reason, datetime.now(timezone.utc).isoformat()))
        await db.commit()


async def create_report(chat_id: int, reporter_id: int, reporter_name: str,
                        target_id: int, target_name: str, message_text: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            INSERT INTO reports
            (chat_id, reporter_id, reporter_name, target_id, target_name, message_text, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
        """, (chat_id, reporter_id, reporter_name, target_id, target_name,
              message_text[:1000], datetime.now(timezone.utc).isoformat()))
        await db.commit()
        return cursor.lastrowid


async def get_open_reports(chat_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT id, reporter_name, target_name, message_text, created_at
            FROM reports WHERE chat_id = ? AND status = 'open'
            ORDER BY id DESC LIMIT 20
        """, (chat_id,))
        return await cursor.fetchall()


async def resolve_report(chat_id: int, report_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE reports SET status = 'closed' WHERE chat_id = ? AND id = ? AND status = 'open'",
            (chat_id, report_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_recent_mod_log(chat_id: int, limit: int = 15):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT name, action, reason, created_at
            FROM moderation_log WHERE chat_id = ?
            ORDER BY id DESC LIMIT ?
        """, (chat_id, limit))
        return await cursor.fetchall()


async def award_activity(user_id: int, name: str, cooldown_seconds: int = 60):
    """Начисляет небольшую награду не чаще одного раза в минуту."""
    now = datetime.now(timezone.utc)
    now_text = now.isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id, name) VALUES (?, ?)",
            (user_id, name),
        )
        cursor = await db.execute(
            "SELECT last_activity, xp, level FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
        last_activity, xp, level = row
        if last_activity:
            try:
                previous = datetime.fromisoformat(last_activity)
                if (now - previous).total_seconds() < cooldown_seconds:
                    await db.commit()
                    return {"awarded": False, "xp": 0, "coins": 0, "level_up": False}
            except ValueError:
                pass

        new_xp = xp + 2
        new_level = new_xp // 100 + 1
        await db.execute(
            """UPDATE users
               SET name = ?, coins = coins + 1, xp = ?, level = ?, last_activity = ?
               WHERE user_id = ?""",
            (name, new_xp, new_level, now_text, user_id),
        )
        await db.commit()
        return {
            "awarded": True,
            "xp": 2,
            "coins": 1,
            "level": new_level,
            "level_up": new_level > level,
        }


async def buy_item(user_id: int, item_id: str, item_name: str, price: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if row is None:
            await db.rollback()
            return "no_user"
        if row[0] < price:
            await db.rollback()
            return "not_enough"
        await db.execute("UPDATE users SET coins = coins - ? WHERE user_id = ?", (price, user_id))
        await db.execute("""
            INSERT INTO inventory (user_id, item_id, item_name, quantity)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(user_id, item_id)
            DO UPDATE SET quantity = quantity + 1
        """, (user_id, item_id, item_name))
        await db.commit()
        return "ok"


async def get_inventory(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT item_name, quantity FROM inventory WHERE user_id = ? ORDER BY item_name",
            (user_id,),
        )
        return await cursor.fetchall()


async def consume_item(user_id: int, item_id: str):
    """Списывает одну единицу предмета, если она есть."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "SELECT quantity FROM inventory WHERE user_id = ? AND item_id = ?",
            (user_id, item_id),
        )
        row = await cursor.fetchone()
        if row is None or row[0] < 1:
            await db.rollback()
            return False
        if row[0] == 1:
            await db.execute(
                "DELETE FROM inventory WHERE user_id = ? AND item_id = ?",
                (user_id, item_id),
            )
        else:
            await db.execute(
                "UPDATE inventory SET quantity = quantity - 1 WHERE user_id = ? AND item_id = ?",
                (user_id, item_id),
            )
        await db.commit()
        return True


async def save_active_mute(chat_id: int, user_id: int, until_at: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO active_mutes (chat_id, user_id, until_at)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET until_at = excluded.until_at
        """, (chat_id, user_id, until_at))
        await db.commit()


async def get_active_mute(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("""
            SELECT chat_id, until_at FROM active_mutes
            WHERE user_id = ? ORDER BY until_at DESC LIMIT 1
        """, (user_id,))
        return await cursor.fetchone()


async def clear_active_mute(chat_id: int, user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM active_mutes WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        await db.commit()



async def award_minigame(user_id: int, coins: int = 0, xp: int = 0):
    """Начисляет награду за мини-игру и обновляет уровень."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "SELECT coins, xp, level FROM users WHERE user_id = ?",
            (user_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            await db.rollback()
            return None
        old_coins, old_xp, old_level = row
        new_coins = max(0, old_coins + coins)
        new_xp = max(0, old_xp + xp)
        new_level = new_xp // 100 + 1
        await db.execute(
            "UPDATE users SET coins = ?, xp = ?, level = ? WHERE user_id = ?",
            (new_coins, new_xp, new_level, user_id),
        )
        await db.commit()
        return {
            "coins": new_coins,
            "xp": new_xp,
            "level": new_level,
            "level_up": new_level > old_level,
        }



async def get_leaderboard(category: str = "level", limit: int = 100):
    """Возвращает зарегистрированных участников для рейтинга."""
    order_columns = {
        "level": "level DESC, xp DESC, coins DESC",
        "coins": "coins DESC, level DESC, xp DESC",
        "reputation": "reputation DESC, level DESC, coins DESC",
        "all": "level DESC, xp DESC, reputation DESC, coins DESC",
    }
    order_by = order_columns.get(category, order_columns["level"])
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            f"""
            SELECT user_id, name, coins, xp, level, reputation
            FROM users
            ORDER BY {order_by}
            LIMIT ?
            """,
            (max(1, min(int(limit), 500)),),
        )
        return await cursor.fetchall()
