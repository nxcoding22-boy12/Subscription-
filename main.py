
import os
import sqlite3
import asyncio
import time
import logging
from datetime import datetime, timedelta, timezone

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters
)

# =============== CONFIG ===============

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "9229548356"))
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "-1006090111791"))
QR_IMAGE_URL = os.getenv("QR_IMAGE_URL", "")
DB_PATH = os.getenv("DB_PATH", "subscriptions.db")

os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)


# =============== DATABASE ===============

def db():
    return sqlite3.connect(DB_PATH, timeout=30)


def setup_db():
    con = db()
    cur = con.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            screenshot TEXT,
            status TEXT DEFAULT 'pending'
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            user_id INTEGER PRIMARY KEY,
            expires_at INTEGER,
            active INTEGER DEFAULT 1
        )
    """)

    cur.execute(
        "INSERT OR IGNORE INTO settings VALUES ('price', '33')"
    )
    cur.execute(
        "INSERT OR IGNORE INTO settings VALUES ('days', '30')"
    )

    con.commit()
    con.close()


def setting(key):
    con = db()
    row = con.execute(
        "SELECT value FROM settings WHERE key=?",
        (key,)
    ).fetchone()
    con.close()
    return row[0] if row else ""


def save_setting(key, value):
    con = db()
    con.execute(
        "INSERT OR REPLACE INTO settings VALUES (?, ?)",
        (key, str(value))
    )
    con.commit()
    con.close()


# =============== START ===============

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    keyboard = [
        [InlineKeyboardButton(
            "💻 NX Subscription",
            callback_data="subscribe"
        )],
        [InlineKeyboardButton(
            "💎 NX PREMIUM",
            callback_data="myplan"
        )]
    ]

    await update.message.reply_text(
        "ʜᴇʟʟᴏ ᴇᴠᴇʀʏᴏɴᴇ!\n\n"
        "Welcome to NX PREMIUM Membership.\n"
        "Click below to get your membership.",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


# =============== SUBSCRIBE ===============

async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query
    await query.answer()

    price = setting("price")
    days = int(setting("days"))

    duration = "Lifetime" if days == 0 else f"{days} Days"

    keyboard = [[
        InlineKeyboardButton(
            "📤 Submit Payment Screenshot",
            callback_data="paid"
        )
    ]]

    text = (
        "💎 NX PREMIUM MEMBERSHIP\n\n"
        f"Price: ₹{price}\n"
        f"Duration: {duration}\n\n"
        "1. Scan the QR Code below.\n"
        "2. Complete your payment.\n"
        "3. Submit your payment screenshot."
    )

    if QR_IMAGE_URL:
        await query.message.reply_photo(
            photo=QR_IMAGE_URL,
            caption=text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
    else:
        await query.message.reply_text(
            text + "\n\nPayment QR is not configured.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )


# =============== PAID BUTTON ===============

async def paid_button(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query
    await query.answer()

    context.user_data["waiting_screenshot"] = True

    await query.message.reply_text(
        "📸 Please send your payment screenshot here.\n\n"
        "Admin will verify your payment."
    )


# =============== SCREENSHOT ===============

async def screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id == ADMIN_ID:
        return

    if not context.user_data.get("waiting_screenshot"):
        await update.message.reply_text(
            "Please click NX Subscription first."
        )
        return

    user = update.effective_user
    photo_id = update.message.photo[-1].file_id

    con = db()
    cur = con.cursor()

    cur.execute("""
        INSERT INTO payments (user_id, username, screenshot)
        VALUES (?, ?, ?)
    """, (
        user.id,
        user.username or "No username",
        photo_id
    ))

    payment_id = cur.lastrowid

    con.commit()
    con.close()

    context.user_data["waiting_screenshot"] = False

    keyboard = [[
        InlineKeyboardButton(
            "✅ Approve",
            callback_data=f"approve:{payment_id}"
        ),
        InlineKeyboardButton(
            "❌ Reject",
            callback_data=f"reject:{payment_id}"
        )
    ]]

    await context.bot.send_photo(
        chat_id=ADMIN_ID,
        photo=photo_id,
        caption=(
            "💰 NEW PAYMENT REQUEST\n\n"
            f"Payment ID: {payment_id}\n"
            f"User ID: {user.id}\n"
            f"Username: @{user.username or 'None'}\n"
            f"Expected amount: ₹{setting('price')}"
        ),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    await update.message.reply_text(
        "✅ Screenshot submitted successfully!\n"
        "Please wait for admin verification."
    )


# =============== APPROVE / REJECT ===============

async def payment_action(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query

    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized!", show_alert=True)
        return

    await query.answer()

    action, payment_id = query.data.split(":")
    payment_id = int(payment_id)

    con = db()
    cur = con.cursor()

    row = cur.execute(
        "SELECT user_id, status FROM payments WHERE id=?",
        (payment_id,)
    ).fetchone()

    if not row:
        con.close()
        await query.message.reply_text("Payment not found.")
        return

    user_id, status = row

    if status != "pending":
        con.close()
        await query.message.reply_text("Already processed.")
        return

    if action == "approve":

        days = int(setting("days"))
        now = int(time.time())

        old = cur.execute(
            "SELECT expires_at, active FROM subscriptions WHERE user_id=?",
            (user_id,)
        ).fetchone()

        if days == 0:
            expiry = 0

        else:
            start_time = now

            if old and old[1] == 1:
                if old[0] == 0:
                    expiry = 0
                elif old[0] > now:
                    start_time = old[0]
                    expiry = start_time + days * 86400
                else:
                    expiry = now + days * 86400
            else:
                expiry = now + days * 86400

        if not (old and old[1] == 1 and old[0] == 0):
            if days == 0:
                expiry = 0

        try:
            invite = await context.bot.create_chat_invite_link(
                chat_id=CHANNEL_ID,
                expire_date=datetime.now(timezone.utc)
                + timedelta(minutes=10),
                member_limit=1
            )
        except Exception:
            con.close()
            logger.exception("Invite creation failed")
            await query.message.reply_text(
                "❌ Invite creation failed.\n"
                "Check CHANNEL_ID and bot admin permissions.\n"
                "Payment remains pending."
            )
            return

        cur.execute("""
            INSERT OR REPLACE INTO subscriptions
            (user_id, expires_at, active)
            VALUES (?, ?, 1)
        """, (user_id, expiry))

        cur.execute(
            "UPDATE payments SET status='approved' "
            "WHERE id=? AND status='pending'",
            (payment_id,)
        )

        if cur.rowcount != 1:
            con.rollback()
            con.close()
            await query.message.reply_text("Already processed.")
            return

        con.commit()
        con.close()

        duration = "Lifetime" if days == 0 else f"{days} Days"

        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    "🎉 PAYMENT APPROVED!\n\n"
                    "💎 NX PREMIUM MEMBERSHIP\n"
                    f"Duration: {duration}\n\n"
                    "Join using your personal invite link:\n"
                    f"{invite.invite_link}\n\n"
                    "⚠️ This link is for one use only "
                    "and expires in 10 minutes."
                )
            )
        except Exception:
            logger.exception("Could not notify user")

        await query.message.reply_text(
            f"✅ Payment #{payment_id} approved."
        )

    elif action == "reject":

        cur.execute(
            "UPDATE payments SET status='rejected' "
            "WHERE id=? AND status='pending'",
            (payment_id,)
        )

        con.commit()
        con.close()

        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    "❌ Your payment request was rejected.\n"
                    "Please contact admin if needed."
                )
            )
        except Exception:
            logger.exception("Could not notify rejected user")

        await query.message.reply_text(
            f"❌ Payment #{payment_id} rejected."
        )


# =============== MY SUBSCRIPTION ===============

async def myplan(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query
    await query.answer()

    con = db()

    row = con.execute(
        "SELECT expires_at, active FROM subscriptions WHERE user_id=?",
        (query.from_user.id,)
    ).fetchone()

    con.close()

    if not row or not row[1]:
        await query.message.reply_text(
            "❌ No active VIP subscription."
        )
        return

    if row[0] == 0:
        await query.message.reply_text(
            "💎 NX PREMIUM\n\nStatus: Lifetime Active ♾️"
        )
        return

    if row[0] <= int(time.time()):
        await query.message.reply_text(
            "⏰ Your subscription has expired."
        )
        return

    expiry = datetime.fromtimestamp(
        row[0], tz=timezone.utc
    ).strftime("%d-%m-%Y %H:%M UTC")

    remaining = row[0] - int(time.time())
    days_left = (remaining + 86399) // 86400

    await query.message.reply_text(
        "💎 NX PREMIUM\n\n"
        "Status: Active ✅\n"
        f"Days remaining: {days_left}\n"
        f"Expires: {expiry}"
    )


# =============== ADMIN PANEL ===============

async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:
        return

    keyboard = [[
        InlineKeyboardButton(
            "📊 Statistics",
            callback_data="stats"
        )
    ]]

    await update.message.reply_text(
        "👑 ADMIN PANEL\n\n"
        "Commands:\n"
        "/setprice 50\n"
        "/setdays 30\n"
        "/stats",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


# =============== STATISTICS ===============

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:
        if update.callback_query:
            await update.callback_query.answer(
                "Not authorized!", show_alert=True
            )
        return

    if update.callback_query:
        await update.callback_query.answer()
        target = update.callback_query.message
    else:
        target = update.message

    con = db()
    cur = con.cursor()
    now = int(time.time())

    members = cur.execute(
        "SELECT COUNT(*) FROM subscriptions "
        "WHERE active=1 AND (expires_at=0 OR expires_at>?)",
        (now,)
    ).fetchone()[0]

    pending = cur.execute(
        "SELECT COUNT(*) FROM payments WHERE status='pending'"
    ).fetchone()[0]

    approved = cur.execute(
        "SELECT COUNT(*) FROM payments WHERE status='approved'"
    ).fetchone()[0]

    con.close()

    duration = setting("days")
    duration = "Lifetime" if duration == "0" else duration + " days"

    await target.reply_text(
        "📊 NX PREMIUM STATISTICS\n\n"
        f"Active subscriptions: {members}\n"
        f"Pending payments: {pending}\n"
        f"Approved payments: {approved}\n"
        f"Price: ₹{setting('price')}\n"
        f"Duration: {duration}"
    )


# =============== SET PRICE ===============

async def setprice(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "Example: /setprice 50"
        )
        return

    try:
        price = float(context.args[0])

        if not 0 < price <= 1000000:
            raise ValueError

    except ValueError:
        await update.message.reply_text(
            "Enter a valid positive price."
        )
        return

    save_setting("price", price)

    await update.message.reply_text(
        f"✅ Price updated to ₹{price:g}"
    )


# =============== SET DAYS ===============

async def setdays(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "Usage:\n"
            "/setdays 7\n"
            "/setdays 30\n"
            "/setdays 90\n"
            "/setdays 365\n"
            "/setdays 0 (Lifetime)"
        )
        return

    try:
        days = int(context.args[0])

        if not 0 <= days <= 3650:
            raise ValueError

    except ValueError:
        await update.message.reply_text(
            "Enter days between 0 and 3650."
        )
        return

    save_setting("days", days)

    duration = "Lifetime ♾️" if days == 0 else f"{days} Days"

    await update.message.reply_text(
        f"✅ Membership duration updated to {duration}."
    )


# =============== EXPIRY CHECK ===============

async def expiry_worker(application: Application):

    while True:

        con = None

        try:
            now = int(time.time())
            con = db()
            cur = con.cursor()

            expired = cur.execute("""
                SELECT user_id FROM subscriptions
                WHERE active=1
                AND expires_at>0
                AND expires_at<=?
            """, (now,)).fetchall()

            for (user_id,) in expired:

                try:
                    await application.bot.ban_chat_member(
                        chat_id=CHANNEL_ID,
                        user_id=user_id
                    )

                    await application.bot.unban_chat_member(
                        chat_id=CHANNEL_ID,
                        user_id=user_id,
                        only_if_banned=True
                    )

                    cur.execute(
                        "UPDATE subscriptions SET active=0 "
                        "WHERE user_id=? AND expires_at>0 AND expires_at<=?",
                        (user_id, now)
                    )

                    try:
                        await application.bot.send_message(
                            chat_id=user_id,
                            text=(
                                "⏰ Your NX PREMIUM membership has expired.\n"
                                "Contact admin for renewal."
                            )
                        )
                    except Exception:
                        logger.info("Could not notify user %s", user_id)

                except Exception:
                    logger.exception(
                        "Could not remove expired member %s",
                        user_id
                    )

            con.commit()

        except Exception:
            logger.exception("Expiry worker error")

        finally:
            if con:
                con.close()

        await asyncio.sleep(300)


# =============== ERROR HANDLER ===============

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):

    logger.error(
        "Telegram update error",
        exc_info=context.error
    )


# =============== POST INIT ===============

async def post_init(application: Application):

    application.create_task(expiry_worker(application))


# =============== MAIN ===============

def main():

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing!")

    setup_db()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("setprice", setprice))
    app.add_handler(CommandHandler("setdays", setdays))

    app.add_handler(
        CallbackQueryHandler(subscribe, pattern="^subscribe$")
    )

    app.add_handler(
        CallbackQueryHandler(paid_button, pattern="^paid$")
    )

    app.add_handler(
        CallbackQueryHandler(myplan, pattern="^myplan$")
    )

    app.add_handler(
        CallbackQueryHandler(stats, pattern="^stats$")
    )

    app.add_handler(
        CallbackQueryHandler(
            payment_action,
            pattern="^(approve|reject):"
        )
    )

    app.add_handler(
        MessageHandler(filters.PHOTO, screenshot)
    )

    app.add_error_handler(error_handler)

    logger.info("NX PREMIUM BOT STARTED!")

    app.run_polling()


if __name__ == "__main__":
    main()
