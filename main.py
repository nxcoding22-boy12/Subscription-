import os
import sqlite3
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ================= CONFIG =================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
QR_IMAGE_URL = os.getenv("QR_IMAGE_URL", "").strip()
DB_PATH = os.getenv("DB_PATH", "subscriptions.db")

PLANS = {
    7: "1 Week",
    14: "2 Weeks",
    30: "1 Month",
    60: "2 Months",
    90: "3 Months",
    180: "6 Months",
}

DEFAULT_PRICES = {
    7: 10,
    14: 20,
    30: 33,
    60: 60,
    90: 90,
    180: 150,
}

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ================= DATABASE =================

def db_connect():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)

    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def setup_db():
    with db_connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                plan_days INTEGER NOT NULL,
                plan_price REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                screenshot_file_id TEXT,
                created_at TEXT NOT NULL,
                reviewed_at TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                user_id INTEGER PRIMARY KEY,
                plan_days INTEGER NOT NULL,
                started_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            )
        """)

        for days, price in DEFAULT_PRICES.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                (f"price_{days}", str(price)),
            )

        # Safe migrations: add tracker fields to existing databases.
        existing = {
            row["name"] for row in conn.execute("PRAGMA table_info(subscriptions)")
        }
        tracker_columns = {
            "is_lifetime": "INTEGER NOT NULL DEFAULT 0",
            "note": "TEXT NOT NULL DEFAULT ''",
            "vip": "INTEGER NOT NULL DEFAULT 0",
            "tracking_enabled": "INTEGER NOT NULL DEFAULT 1",
        }
        for column, definition in tracker_columns.items():
            if column not in existing:
                conn.execute(
                    f"ALTER TABLE subscriptions ADD COLUMN {column} {definition}"
                )
        conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES('expiry_tracking', '1')"
        )


def get_price(days: int) -> float:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?",
            (f"price_{days}",),
        ).fetchone()

    if row is None:
        return float(DEFAULT_PRICES[days])
    return float(row["value"])


def save_setting(key: str, value) -> None:
    with db_connect() as conn:
        conn.execute(
            """
            INSERT INTO settings(key, value) VALUES(?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, str(value)),
        )


def get_payment(payment_id: int):
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM payments WHERE id = ?",
            (payment_id,),
        ).fetchone()


# ================= KEYBOARDS =================

def home_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💎 NX Subscription", callback_data="subscribe")],
        [InlineKeyboardButton("👑 NX PREMIUM / My Plan", callback_data="myplan")],
    ])


def plans_keyboard():
    rows = []
    for days, name in PLANS.items():
        price = get_price(days)
        rows.append([
            InlineKeyboardButton(
                f"{name} — ₹{price:g}",
                callback_data=f"plan_{days}",
            )
        ])
    rows.append([InlineKeyboardButton("⬅️ Back", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def review_keyboard(payment_id: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve", callback_data=f"approve_{payment_id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"reject_{payment_id}"),
        ]
    ])


# ================= START / MENU =================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "👑 Welcome to NX PREMIUM!\n\n"
        "Choose an option below:\n"
        "💎 NX Subscription — View available plans\n"
        "👑 NX PREMIUM — Check your membership"
    )
    await update.effective_message.reply_text(
        text,
        reply_markup=home_keyboard(),
    )


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "home":
        await query.edit_message_text(
            "👑 NX PREMIUM\n\nSelect an option:",
            reply_markup=home_keyboard(),
        )
    elif query.data == "subscribe":
        await query.edit_message_text(
            "💎 Select your subscription plan:",
            reply_markup=plans_keyboard(),
        )
    elif query.data == "myplan":
        await show_myplan(query.from_user.id, query.message, edit=True)


# ================= PLAN / PAYMENT =================

async def select_plan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    try:
        days = int(query.data.split("_", 1)[1])
    except (ValueError, IndexError):
        await query.message.reply_text("Invalid plan. Please use /start.")
        return

    if days not in PLANS:
        await query.message.reply_text("This plan is not available.")
        return

    price = get_price(days)
    context.user_data["selected_plan_days"] = days

    payment_text = (
        f"💎 Plan: {PLANS[days]}\n"
        f"💰 Amount: ₹{price:g}\n\n"
        "Please complete the payment using the QR code/payment details.\n"
        "After payment, send the payment screenshot here.\n\n"
        "Your membership will be activated after admin approval."
    )

    if QR_IMAGE_URL:
        try:
            await query.message.reply_photo(
                photo=QR_IMAGE_URL,
                caption=payment_text,
            )
        except Exception:
            logger.exception("Could not send QR image")
            await query.message.reply_text(payment_text)
    else:
        await query.message.reply_text(
            payment_text + "\n\n(Admin: set QR_IMAGE_URL in Render environment variables.)"
        )


async def screenshot_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user

    days = context.user_data.get("selected_plan_days")
    if days not in PLANS:
        await message.reply_text(
            "Please select a subscription plan first using /start."
        )
        return

    if not message.photo:
        await message.reply_text("Please send the payment screenshot as a photo.")
        return

    file_id = message.photo[-1].file_id
    price = get_price(days)
    username = user.username or ""

    with db_connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO payments
            (user_id, username, plan_days, plan_price, status,
             screenshot_file_id, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                user.id,
                username,
                days,
                price,
                file_id,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        payment_id = cursor.lastrowid

    admin_caption = (
        "💳 NEW PAYMENT REQUEST\n\n"
        f"🆔 Payment ID: {payment_id}\n"
        f"👤 User ID: {user.id}\n"
        f"🔗 Username: @{username if username else 'No username'}\n"
        f"📦 Plan: {PLANS[days]}\n"
        f"💰 Amount: ₹{price:g}\n"
        "📌 Status: Pending"
    )

    try:
        await context.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=file_id,
            caption=admin_caption,
            reply_markup=review_keyboard(payment_id),
        )
        await message.reply_text(
            f"✅ Payment screenshot submitted!\n"
            f"Payment ID: {payment_id}\n\n"
            "Please wait for admin approval."
        )
        context.user_data.pop("selected_plan_days", None)
    except Exception:
        logger.exception("Could not send payment request to admin")
        await message.reply_text(
            f"Your screenshot was saved, but admin notification failed.\n"
            f"Payment ID: {payment_id}\n"
            "Please contact the admin and share this Payment ID."
        )


# ================= APPROVE / REJECT =================

async def payment_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    if query.from_user.id != ADMIN_ID:
        await query.answer("Only admin can do this.", show_alert=True)
        return

    await query.answer()

    action, payment_id_text = query.data.split("_", 1)
    try:
        payment_id = int(payment_id_text)
    except ValueError:
        await query.edit_message_caption(caption="Invalid payment ID.")
        return

    payment = get_payment(payment_id)
    if payment is None:
        await query.edit_message_caption(caption="Payment not found.")
        return

    if payment["status"] != "pending":
        await query.edit_message_caption(
            caption=f"Payment #{payment_id} is already {payment['status']}."
        )
        return

    if action == "reject":
        with db_connect() as conn:
            conn.execute(
                """
                UPDATE payments
                SET status = 'rejected', reviewed_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (datetime.now(timezone.utc).isoformat(), payment_id),
            )

        try:
            await context.bot.send_message(
                chat_id=payment["user_id"],
                text=(
                    f"❌ Your payment request #{payment_id} was rejected.\n"
                    "Please contact the admin if you think this is a mistake."
                ),
            )
        except Exception:
            logger.exception("Could not notify user about rejected payment")

        await query.edit_message_caption(
            caption=f"❌ Payment #{payment_id} rejected."
        )
        return

    if action != "approve":
        return

    if not CHANNEL_ID:
        await query.message.reply_text("CHANNEL_ID is missing in Render environment variables.")
        return

    try:
        expiry_date = datetime.now(timezone.utc) + timedelta(minutes=10)
        invite = await context.bot.create_chat_invite_link(
            chat_id=CHANNEL_ID,
            member_limit=1,
            expire_date=expiry_date,
        )
    except Exception:
        logger.exception("Invite link creation failed")
        await query.message.reply_text(
            "Could not create invite link. Check CHANNEL_ID and bot channel permissions."
        )
        return

    now = datetime.now(timezone.utc)
    with db_connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT status FROM payments WHERE id = ?",
            (payment_id,),
        ).fetchone()

        if current is None or current["status"] != "pending":
            conn.rollback()
            await query.edit_message_caption(
                caption=f"Payment #{payment_id} was already processed."
            )
            return

        old_sub = conn.execute(
            "SELECT expires_at FROM subscriptions WHERE user_id = ?",
            (payment["user_id"],),
        ).fetchone()

        start_from = now
        if old_sub:
            try:
                old_expiry = datetime.fromisoformat(old_sub["expires_at"])
                if old_expiry > now:
                    start_from = old_expiry
            except ValueError:
                pass

        new_expiry = start_from + timedelta(days=payment["plan_days"])

        conn.execute(
            """
            INSERT INTO subscriptions
            (user_id, plan_days, started_at, expires_at, status)
            VALUES (?, ?, ?, ?, 'active')
            ON CONFLICT(user_id) DO UPDATE SET
                plan_days = excluded.plan_days,
                started_at = excluded.started_at,
                expires_at = excluded.expires_at,
                status = 'active'
            """,
            (
                payment["user_id"],
                payment["plan_days"],
                now.isoformat(),
                new_expiry.isoformat(),
            ),
        )

        conn.execute(
            """
            UPDATE payments
            SET status = 'approved', reviewed_at = ?
            WHERE id = ?
            """,
            (now.isoformat(), payment_id),
        )
        conn.commit()

    try:
        await context.bot.send_message(
            chat_id=payment["user_id"],
            text=(
                "🎉 Your NX PREMIUM payment is approved!\n\n"
                f"📦 Plan: {PLANS[payment['plan_days']]}\n"
                f"📅 Valid until: {new_expiry.strftime('%d %b %Y, %H:%M UTC')}\n\n"
                "🔗 Join using this one-time invite link (valid for 10 minutes):\n"
                f"{invite.invite_link}\n\n"
                "Use /myplan to check your membership."
            ),
        )
    except Exception:
        logger.exception("Could not send invite notification to user")

    await query.edit_message_caption(
        caption=(
            f"✅ Payment #{payment_id} approved.\n"
            f"User ID: {payment['user_id']}\n"
            f"Plan: {PLANS[payment['plan_days']]}\n"
            "Subscription saved."
        )
    )


# ================= RESEND INVITE =================

async def resendinvite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.effective_message.reply_text(
            "Usage: /resendinvite PAYMENT_ID\nExample: /resendinvite 12"
        )
        return

    try:
        payment_id = int(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("Payment ID must be a number.")
        return

    payment = get_payment(payment_id)
    if payment is None:
        await update.effective_message.reply_text("Payment not found.")
        return

    if payment["user_id"] != update.effective_user.id and update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("You cannot access this payment.")
        return

    if payment["status"] != "approved":
        await update.effective_message.reply_text("This payment is not approved yet.")
        return

    if not CHANNEL_ID:
        await update.effective_message.reply_text("CHANNEL_ID is not configured.")
        return

    try:
        invite = await context.bot.create_chat_invite_link(
            chat_id=CHANNEL_ID,
            member_limit=1,
            expire_date=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        await update.effective_message.reply_text(
            "🔗 Your new one-time invite link (valid for 10 minutes):\n"
            f"{invite.invite_link}"
        )
    except Exception:
        logger.exception("Could not resend invite")
        await update.effective_message.reply_text(
            "Could not create invite. Please contact the admin."
        )


# ================= MY PLAN =================

async def show_myplan(user_id: int, message, edit: bool = False):
    with db_connect() as conn:
        row = conn.execute(
            "SELECT * FROM subscriptions WHERE user_id = ?",
            (user_id,),
        ).fetchone()

    if row is None:
        text = "❌ You do not have an active NX PREMIUM subscription."
    else:
        try:
            expiry = datetime.fromisoformat(row["expires_at"])
            if expiry <= datetime.now(timezone.utc):
                with db_connect() as conn:
                    conn.execute(
                        "UPDATE subscriptions SET status = 'expired' WHERE user_id = ?",
                        (user_id,),
                    )
                text = "⌛ Your NX PREMIUM subscription has expired."
            else:
                plan_name = PLANS.get(row["plan_days"], f"{row['plan_days']} Days")
                text = (
                    "👑 NX PREMIUM — MY PLAN\n\n"
                    "🟢 Status: Active\n"
                    f"📦 Plan: {plan_name}\n"
                    f"📅 Expiry: {expiry.strftime('%d %b %Y, %H:%M UTC')}"
                )
        except (ValueError, TypeError):
            text = "Could not read your subscription expiry. Please contact admin."

    if edit:
        await message.edit_text(text, reply_markup=home_keyboard())
    else:
        await message.reply_text(text, reply_markup=home_keyboard())


async def myplan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_myplan(
        update.effective_user.id,
        update.effective_message,
        edit=False,
    )


# ================= ADMIN COMMANDS =================

async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Admin only.")
        return

    await update.effective_message.reply_text(
        "👑 ADMIN PANEL\n\n"
        "Commands:\n"
        "/stats - Bot statistics\n"
        "/setprice DAYS PRICE - Change plan price\n"
        "/resendinvite PAYMENT_ID - Create a new invite link\n\n"
        "Examples:\n"
        "/setprice 7 10\n"
        "/setprice 30 33"
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Admin only.")
        return

    with db_connect() as conn:
        total_payments = conn.execute(
            "SELECT COUNT(*) AS n FROM payments"
        ).fetchone()["n"]
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM payments WHERE status = 'pending'"
        ).fetchone()["n"]
        approved = conn.execute(
            "SELECT COUNT(*) AS n FROM payments WHERE status = 'approved'"
        ).fetchone()["n"]
        active = conn.execute(
            """
            SELECT COUNT(*) AS n FROM subscriptions
            WHERE status = 'active' AND expires_at > ?
            """,
            (datetime.now(timezone.utc).isoformat(),),
        ).fetchone()["n"]

    await update.effective_message.reply_text(
        "📊 NX PREMIUM STATS\n\n"
        f"💳 Total payments: {total_payments}\n"
        f"⏳ Pending payments: {pending}\n"
        f"✅ Approved payments: {approved}\n"
        f"👑 Active subscriptions: {active}"
    )


async def setprice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Admin only.")
        return

    if len(context.args) != 2:
        await update.effective_message.reply_text(
            "Usage: /setprice DAYS PRICE\n\n"
            "Examples:\n"
            "/setprice 7 10\n"
            "/setprice 14 20\n"
            "/setprice 30 33\n"
            "/setprice 60 60\n"
            "/setprice 90 90\n"
            "/setprice 180 150"
        )
        return

    try:
        days = int(context.args[0])
        price = float(context.args[1])
        if days not in PLANS or price <= 0:
            raise ValueError
    except ValueError:
        await update.effective_message.reply_text(
            "Invalid input. Use a valid plan duration and a price greater than zero."
        )
        return

    save_setting(f"price_{days}", price)
    await update.effective_message.reply_text(
        f"✅ {PLANS[days]} price updated to ₹{price:g}"
    )



# ================= MEMBER TRACKER (ADMIN) =================

def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def tracker_dashboard_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👥 Members", callback_data="trk_list_active_0"),
            InlineKeyboardButton("📊 Dashboard", callback_data="trk_dashboard"),
        ],
        [
            InlineKeyboardButton("📜 Payment History", callback_data="trk_history_0"),
            InlineKeyboardButton("🏠 Home", callback_data="trk_home"),
        ],
        [InlineKeyboardButton("⏯ Stop / Resume Tracking", callback_data="trk_toggle")],
    ])


def tracker_member_keyboard(user_id: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➕ 1 Week", callback_data=f"trk_add_7_{user_id}"),
            InlineKeyboardButton("➕ 1 Month", callback_data=f"trk_add_30_{user_id}"),
            InlineKeyboardButton("➕ 3 Months", callback_data=f"trk_add_90_{user_id}"),
        ],
        [
            InlineKeyboardButton("♾ Lifetime", callback_data=f"trk_life_{user_id}"),
            InlineKeyboardButton("✏️ Custom", callback_data=f"trk_custom_{user_id}"),
            InlineKeyboardButton("📝 Note", callback_data=f"trk_note_{user_id}"),
        ],
        [
            InlineKeyboardButton("🛡 VIP On/Off", callback_data=f"trk_vip_{user_id}"),
            InlineKeyboardButton("📜 History", callback_data=f"trk_userhist_{user_id}"),
        ],
        [
            InlineKeyboardButton("⏯ Tracking On/Off", callback_data=f"trk_usertrack_{user_id}"),
            InlineKeyboardButton("🚫 Remove Member", callback_data=f"trk_remove_{user_id}"),
        ],
        [
            InlineKeyboardButton("⬅️ Members", callback_data="trk_list_active_0"),
            InlineKeyboardButton("🏠 Dashboard", callback_data="trk_dashboard"),
        ],
    ])


def tracker_name(row) -> str:
    username = row["username"] if "username" in row.keys() else ""
    return f"@{username}" if username else f"User {row['user_id']}"


def get_tracker_rows(category="active", limit=8, offset=0):
    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        if category == "active":
            sql = """SELECT s.*, (SELECT p.username FROM payments p
                     WHERE p.user_id=s.user_id ORDER BY p.id DESC LIMIT 1) AS username
                     FROM subscriptions s
                     WHERE s.status='active' AND (s.is_lifetime=1 OR s.expires_at>?)
                     ORDER BY s.expires_at LIMIT ? OFFSET ?"""
            args = (now, limit, offset)
        elif category == "expiring":
            soon = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
            sql = """SELECT s.*, (SELECT p.username FROM payments p
                     WHERE p.user_id=s.user_id ORDER BY p.id DESC LIMIT 1) AS username
                     FROM subscriptions s
                     WHERE s.status='active' AND s.is_lifetime=0
                     AND s.expires_at>? AND s.expires_at<=?
                     ORDER BY s.expires_at LIMIT ? OFFSET ?"""
            args = (now, soon, limit, offset)
        elif category == "lifetime":
            sql = """SELECT s.*, (SELECT p.username FROM payments p
                     WHERE p.user_id=s.user_id ORDER BY p.id DESC LIMIT 1) AS username
                     FROM subscriptions s WHERE s.is_lifetime=1
                     ORDER BY s.user_id LIMIT ? OFFSET ?"""
            args = (limit, offset)
        else:
            sql = """SELECT s.*, (SELECT p.username FROM payments p
                     WHERE p.user_id=s.user_id ORDER BY p.id DESC LIMIT 1) AS username
                     FROM subscriptions s
                     WHERE s.status='expired' OR (s.is_lifetime=0 AND s.expires_at<=?)
                     ORDER BY s.expires_at DESC LIMIT ? OFFSET ?"""
            args = (now, limit, offset)
        return conn.execute(sql, args).fetchall()


async def tracker_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("Admin only.", show_alert=True)
        return
    await query.answer()
    now = datetime.now(timezone.utc).isoformat()
    soon = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    with db_connect() as conn:
        active = conn.execute(
            """SELECT COUNT(*) n FROM subscriptions
               WHERE status='active' AND (is_lifetime=1 OR expires_at>?)""", (now,)
        ).fetchone()["n"]
        expiring = conn.execute(
            """SELECT COUNT(*) n FROM subscriptions
               WHERE status='active' AND is_lifetime=0
               AND expires_at>? AND expires_at<=?""", (now, soon)
        ).fetchone()["n"]
        lifetime = conn.execute(
            "SELECT COUNT(*) n FROM subscriptions WHERE is_lifetime=1"
        ).fetchone()["n"]
        past = conn.execute(
            """SELECT COUNT(*) n FROM subscriptions
               WHERE status='expired' OR (is_lifetime=0 AND expires_at<=?)""", (now,)
        ).fetchone()["n"]
        tracking = conn.execute(
            "SELECT value FROM settings WHERE key='expiry_tracking'"
        ).fetchone()["value"]
    text = (
        "👑 NX PREMIUM · MEMBER TRACKER\n\n"
        f"🟢 Active members: {active}\n"
        f"⏰ Expiring in 7 days: {expiring}\n"
        f"♾ Lifetime members: {lifetime}\n"
        f"📁 Past / expired: {past}\n"
        f"⚙️ Automatic removal: {'ON' if tracking == '1' else 'PAUSED'}\n\n"
        "Choose a section below."
    )
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 Active", callback_data="trk_list_active_0"),
         InlineKeyboardButton("⏰ Expiring", callback_data="trk_list_expiring_0")],
        [InlineKeyboardButton("♾ Lifetime", callback_data="trk_list_lifetime_0"),
         InlineKeyboardButton("📁 Past", callback_data="trk_list_past_0")],
        [InlineKeyboardButton("📜 Payment History", callback_data="trk_history_0")],
        [InlineKeyboardButton("⏯ Stop / Resume Tracking", callback_data="trk_toggle")],
        [InlineKeyboardButton("🏠 Home", callback_data="trk_home")],
    ]))


async def tracker_list(update: Update, context: ContextTypes.DEFAULT_TYPE, category: str, page: int):
    query = update.callback_query
    rows = get_tracker_rows(category, limit=8, offset=page * 8)
    labels = {
        "active": "🟢 Active members",
        "expiring": "⏰ Expiring soon",
        "lifetime": "♾ Lifetime members",
        "past": "📁 Past / expired members",
    }
    lines = [f"👥 {labels[category]} · Page {page + 1}", ""]
    buttons = []
    for row in rows:
        name = tracker_name(row)
        if row["is_lifetime"]:
            remaining = "Lifetime"
        else:
            expiry = datetime.fromisoformat(row["expires_at"])
            remaining = "Expired" if expiry <= datetime.now(timezone.utc) else (
                f"{max(0, (expiry - datetime.now(timezone.utc)).days)}d left"
            )
        lines.append(f"• {name} · ID {row['user_id']} · {remaining}")
        buttons.append([InlineKeyboardButton(
            f"{'🟢' if row['status'] == 'active' else '⚪'} {name} · {remaining}",
            callback_data=f"trk_member_{row['user_id']}"
        )])
    if not rows:
        lines.append("No members in this section.")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"trk_list_{category}_{page-1}"))
    if len(rows) == 8:
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"trk_list_{category}_{page+1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton("⬅️ Dashboard", callback_data="trk_dashboard")])
    await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


async def tracker_member(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int):
    query = update.callback_query
    with db_connect() as conn:
        row = conn.execute(
            """SELECT s.*, (SELECT p.username FROM payments p
               WHERE p.user_id=s.user_id ORDER BY p.id DESC LIMIT 1) username
               FROM subscriptions s WHERE s.user_id=?""", (user_id,)
        ).fetchone()
    if row is None:
        await query.edit_message_text("Member record not found.", reply_markup=tracker_dashboard_keyboard())
        return
    if row["is_lifetime"]:
        expiry_text, left = "Lifetime", "Unlimited"
    else:
        expiry = datetime.fromisoformat(row["expires_at"])
        expiry_text = expiry.strftime("%d %b %Y, %H:%M UTC")
        delta = expiry - datetime.now(timezone.utc)
        left = "Expired" if delta.total_seconds() <= 0 else f"{delta.days} days"
    name = tracker_name(row)
    text = (
        f"👤 NX PREMIUM · MEMBER CARD\n\n"
        f"Name: {name}\n"
        f"🆔 User ID: {user_id}\n"
        f"🟢 Status: {row['status'].title()}\n"
        f"📦 Plan: {'Lifetime' if row['is_lifetime'] else PLANS.get(row['plan_days'], str(row['plan_days'])+' days')}\n"
        f"📅 Expires: {expiry_text}\n"
        f"⏳ Remaining: {left}\n"
        f"🛡 VIP: {'Yes' if row['vip'] else 'No'}\n"
        f"📝 Note: {row['note'] or 'None'}\n"
        f"⚙️ Tracking: {'On' if row['tracking_enabled'] else 'Off'}"
    )
    await query.edit_message_text(text, reply_markup=tracker_member_keyboard(user_id))


async def tracker_history(update: Update, context: ContextTypes.DEFAULT_TYPE, page=0, user_id=None):
    query = update.callback_query
    with db_connect() as conn:
        if user_id is None:
            rows = conn.execute(
                "SELECT * FROM payments ORDER BY id DESC LIMIT 8 OFFSET ?", (page * 8,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM payments WHERE user_id=? ORDER BY id DESC LIMIT 8 OFFSET ?",
                (user_id, page * 8)
            ).fetchall()
    lines = ["📜 PAYMENT HISTORY", ""]
    for p in rows:
        lines.append(
            f"#{p['id']} · User {p['user_id']} · {PLANS.get(p['plan_days'], str(p['plan_days'])+'d')} "
            f"· ₹{p['plan_price']:g} · {p['status'].upper()}"
        )
    if not rows:
        lines.append("No payment records.")
    kb = [[InlineKeyboardButton("⬅️ Back", callback_data=f"trk_member_{user_id}" if user_id else "trk_dashboard")]]
    if len(rows) == 8:
        kb.insert(0, [InlineKeyboardButton("Next ➡️", callback_data=f"trk_history_{page+1}")])
    await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(kb))


async def tracker_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    if not is_admin(query.from_user.id):
        await query.answer("Admin only.", show_alert=True)
        return
    if data == "trk_dashboard":
        await tracker_dashboard(update, context)
        return
    if data == "trk_home":
        await query.answer()
        await query.edit_message_text("👑 NX PREMIUM Admin Tracker", reply_markup=tracker_dashboard_keyboard())
        return
    if data == "trk_toggle":
        with db_connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='expiry_tracking'").fetchone()
            new_value = "0" if row and row["value"] == "1" else "1"
            conn.execute(
                """INSERT INTO settings(key,value) VALUES('expiry_tracking',?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (new_value,)
            )
        await tracker_dashboard(update, context)
        return
    if data.startswith("trk_list_"):
        _, _, category, page = data.split("_", 3)
        await query.answer()
        await tracker_list(update, context, category, int(page))
        return
    if data.startswith("trk_member_"):
        await query.answer()
        await tracker_member(update, context, int(data.rsplit("_", 1)[1]))
        return
    if data.startswith("trk_history_"):
        await query.answer()
        await tracker_history(update, context, int(data.rsplit("_", 1)[1]))
        return
    if data.startswith("trk_userhist_"):
        await query.answer()
        await tracker_history(update, context, 0, int(data.rsplit("_", 1)[1]))
        return

    parts = data.split("_")
    action = parts[1]
    user_id = int(parts[-1])
    if action in ("add", "life", "custom", "note", "vip", "usertrack", "remove"):
        await query.answer()
        if action == "add":
            days = int(parts[2])
            with db_connect() as conn:
                row = conn.execute("SELECT * FROM subscriptions WHERE user_id=?", (user_id,)).fetchone()
                if row is None:
                    await query.message.reply_text("Member record not found.")
                    return
                now = datetime.now(timezone.utc)
                expiry = datetime.fromisoformat(row["expires_at"])
                base = expiry if expiry > now and not row["is_lifetime"] else now
                new_expiry = base + timedelta(days=days)
                conn.execute(
                    """UPDATE subscriptions SET plan_days=?, started_at=?, expires_at=?,
                       status='active', is_lifetime=0 WHERE user_id=?""",
                    (days, now.isoformat(), new_expiry.isoformat(), user_id)
                )
            await tracker_member(update, context, user_id)
        elif action == "life":
            with db_connect() as conn:
                conn.execute(
                    "UPDATE subscriptions SET is_lifetime=1,status='active' WHERE user_id=?", (user_id,)
                )
            await tracker_member(update, context, user_id)
        elif action in ("custom", "note"):
            context.user_data["tracker_pending"] = {"action": action, "user_id": user_id}
            prompt = "Send the number of days to add (example: 45)." if action == "custom" else "Send the member note."
            await query.message.reply_text(prompt + "\nSend /cancel to cancel.")
        elif action == "vip":
            with db_connect() as conn:
                conn.execute("UPDATE subscriptions SET vip=CASE vip WHEN 1 THEN 0 ELSE 1 END WHERE user_id=?", (user_id,))
            await tracker_member(update, context, user_id)
        elif action == "usertrack":
            with db_connect() as conn:
                conn.execute("UPDATE subscriptions SET tracking_enabled=CASE tracking_enabled WHEN 1 THEN 0 ELSE 1 END WHERE user_id=?", (user_id,))
            await tracker_member(update, context, user_id)
        elif action == "remove":
            try:
                await context.bot.ban_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
                await context.bot.unban_chat_member(chat_id=CHANNEL_ID, user_id=user_id, only_if_banned=True)
                with db_connect() as conn:
                    conn.execute("UPDATE subscriptions SET status='expired' WHERE user_id=?", (user_id,))
                await query.message.reply_text("Member removed from the channel and marked expired.")
            except Exception:
                logger.exception("Manual member removal failed")
                await query.message.reply_text("Could not remove member. Check bot admin permissions and channel ID.")


async def tracker_custom_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pending = context.user_data.get("tracker_pending")
    if not pending:
        return
    if update.effective_user.id != ADMIN_ID:
        return
    value = update.effective_message.text.strip()
    if value.lower() == "/cancel":
        context.user_data.pop("tracker_pending", None)
        await update.effective_message.reply_text("Cancelled.")
        return
    user_id = pending["user_id"]
    if pending["action"] == "custom":
        try:
            days = int(value)
            if not 1 <= days <= 36500:
                raise ValueError
        except ValueError:
            await update.effective_message.reply_text("Enter a valid number of days (1–36500), or /cancel.")
            return
        with db_connect() as conn:
            row = conn.execute("SELECT expires_at,is_lifetime FROM subscriptions WHERE user_id=?", (user_id,)).fetchone()
            if row is None:
                await update.effective_message.reply_text("Member record not found.")
                context.user_data.pop("tracker_pending", None)
                return
            now = datetime.now(timezone.utc)
            old = datetime.fromisoformat(row["expires_at"])
            base = old if old > now and not row["is_lifetime"] else now
            expiry = base + timedelta(days=days)
            conn.execute(
                """UPDATE subscriptions SET plan_days=?,started_at=?,expires_at=?,
                   status='active',is_lifetime=0 WHERE user_id=?""",
                (days, now.isoformat(), expiry.isoformat(), user_id)
            )
        await update.effective_message.reply_text(f"✅ Added {days} days. New expiry: {expiry:%d %b %Y %H:%M UTC}")
    else:
        with db_connect() as conn:
            conn.execute("UPDATE subscriptions SET note=? WHERE user_id=?", (value[:500], user_id))
        await update.effective_message.reply_text("✅ Member note saved.")
    context.user_data.pop("tracker_pending", None)


async def cancel_tracker_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.pop("tracker_pending", None):
        await update.effective_message.reply_text("Cancelled.")
    else:
        await update.effective_message.reply_text("Nothing to cancel.")


async def members_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    await update.effective_message.reply_text(
        "👑 NX PREMIUM · MEMBER TRACKER", reply_markup=tracker_dashboard_keyboard()
    )


async def dashboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin only.")
        return
    # Reuse the same dashboard display without requiring a callback query.
    now = datetime.now(timezone.utc).isoformat()
    soon = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    with db_connect() as conn:
        active = conn.execute("SELECT COUNT(*) n FROM subscriptions WHERE status='active' AND (is_lifetime=1 OR expires_at>?)", (now,)).fetchone()["n"]
        expiring = conn.execute("SELECT COUNT(*) n FROM subscriptions WHERE status='active' AND is_lifetime=0 AND expires_at>? AND expires_at<=?", (now, soon)).fetchone()["n"]
        lifetime = conn.execute("SELECT COUNT(*) n FROM subscriptions WHERE is_lifetime=1").fetchone()["n"]
        past = conn.execute("SELECT COUNT(*) n FROM subscriptions WHERE status='expired' OR (is_lifetime=0 AND expires_at<=?)", (now,)).fetchone()["n"]
        tracking = conn.execute("SELECT value FROM settings WHERE key='expiry_tracking'").fetchone()["value"]
    await update.effective_message.reply_text(
        f"📊 NX PREMIUM DASHBOARD\n\n🟢 Active: {active}\n⏰ Expiring in 7 days: {expiring}\n♾ Lifetime: {lifetime}\n📁 Past: {past}\n⚙️ Auto removal: {'ON' if tracking == '1' else 'PAUSED'}",
        reply_markup=tracker_dashboard_keyboard()
    )


# ================= AUTOMATIC EXPIRY =================

async def expiry_worker(application: Application):
    while True:
        try:
            now = datetime.now(timezone.utc)
            with db_connect() as conn:
                tracking = conn.execute(
                    "SELECT value FROM settings WHERE key='expiry_tracking'"
                ).fetchone()
                if tracking and tracking["value"] != "1":
                    await asyncio.sleep(60)
                    continue
                expired_rows = conn.execute(
                    """
                    SELECT user_id FROM subscriptions
                    WHERE status = 'active' AND is_lifetime = 0
                      AND tracking_enabled = 1 AND expires_at <= ?
                    """,
                    (now.isoformat(),),
                ).fetchall()

            for row in expired_rows:
                user_id = row["user_id"]
                try:
                    await application.bot.ban_chat_member(
                        chat_id=CHANNEL_ID,
                        user_id=user_id,
                    )
                    await application.bot.unban_chat_member(
                        chat_id=CHANNEL_ID,
                        user_id=user_id,
                        only_if_banned=True,
                    )
                    with db_connect() as conn:
                        conn.execute(
                            "UPDATE subscriptions SET status = 'expired' WHERE user_id = ?",
                            (user_id,),
                        )
                    try:
                        await application.bot.send_message(
                            chat_id=user_id,
                            text="⌛ Your NX PREMIUM subscription has expired.",
                        )
                    except Exception:
                        logger.info("Could not notify expired user %s", user_id)
                except Exception:
                    logger.exception("Could not remove expired user %s", user_id)

        except Exception:
            logger.exception("Expiry worker error")

        await asyncio.sleep(60)


async def post_init(application: Application):
    setup_db()
    application.create_task(expiry_worker(application))


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error(
        "Unhandled bot error",
        exc_info=(type(context.error), context.error, context.error.__traceback__)
        if context.error else None,
    )


# ================= MAIN =================

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")
    if ADMIN_ID == 0:
        raise RuntimeError("Set ADMIN_ID to your numeric Telegram user ID.")
    if not CHANNEL_ID:
        raise RuntimeError("Set CHANNEL_ID to your private channel ID.")

    setup_db()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("myplan", myplan))
    application.add_handler(CommandHandler("admin", admin))
    application.add_handler(CommandHandler("stats", stats))
    application.add_handler(CommandHandler("setprice", setprice))
    application.add_handler(CommandHandler("resendinvite", resendinvite))
    application.add_handler(CommandHandler("members", members_command))
    application.add_handler(CommandHandler("dashboard", dashboard_command))
    application.add_handler(CommandHandler("cancel", cancel_tracker_input))

    application.add_handler(CallbackQueryHandler(tracker_callback, pattern=r"^trk_"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, tracker_custom_input))

    application.add_handler(CallbackQueryHandler(menu_callback, pattern=r"^(home|subscribe|myplan)$"))
    application.add_handler(CallbackQueryHandler(select_plan, pattern=r"^plan_\d+$"))
    application.add_handler(CallbackQueryHandler(payment_action, pattern=r"^(approve|reject)_\d+$"))

    application.add_handler(MessageHandler(filters.PHOTO, screenshot_received))
    application.add_error_handler(error_handler)

    logger.info("NX PREMIUM bot is starting...")
    application.run_polling()


if __name__ == "__main__":
    main()
