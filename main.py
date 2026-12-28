
import os
import sqlite3
import asyncio
import time
from datetime import datetime, timedelta, timezone

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters
)

# ================= CONFIG =================

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "9229548356"))
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "-1006090111791"))
QR_IMAGE_URL = os.getenv("QR_IMAGE_URL", "")
DB_PATH = os.getenv("DB_PATH", "/data/subscriptions.db")

os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)


# ================= DATABASE =================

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
        "SELECT value FROM settings WHERE key=?", (key,)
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


# ================= START =================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    keyboard = [
        [
            InlineKeyboardButton(
                "💻 Nx Subscription",
                callback_data="subscribe"
            )
        ],
        [
            InlineKeyboardButton(
                "NX PREMIUM",
                callback_data="myplan"
            )
        ]
    ]

    welcome_text = (
        "ʜᴇʟʟᴏ ᴇᴠᴇʀʏᴏɴᴇ, ɪꜰ ᴀɴʏᴏɴᴇ ᴡᴀɴᴛꜱ ᴛᴏ ɢᴇᴛ "
        "ᴍᴇᴍʙᴇʀꜱʜɪᴘ ꜰᴏʀ ᴛʜᴇ ɴx ᴘʀᴇᴍɪᴜᴍ ɢʀᴏᴜᴘ, "
        "ᴘʟᴇᴀꜱᴇ ᴄʟɪᴄᴋ ᴛʜᴇ ʙᴜᴛᴛᴏɴ ʙᴇʟᴏᴡ ᴀɴᴅ "
        "ᴄʜᴏᴏꜱᴇ ʜᴏᴡ ᴍᴀɴʏ ᴍᴏɴᴛʜꜱ ᴏꜰ "
        "ᴍᴇᴍʙᴇʀꜱʜɪᴘ ʏᴏᴜ ᴡᴀɴᴛ"
    )

    await update.message.reply_text(
        welcome_text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )



# ================= SUBSCRIBE =================

async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query
    await query.answer()

    price = setting("price")
    days = setting("days")

    keyboard = [[
        InlineKeyboardButton(
            "📤 Submit Payment Screenshot",
            callback_data="paid"
        )
    ]]

    text = (
        "ʜᴇʟʟᴏ ᴇᴠᴇʀʏᴏɴᴇ, ɪꜰ ᴀɴʏᴏɴᴇ ᴡᴀɴᴛꜱ ᴛᴏ ɢᴇᴛ "
        "ᴍᴇᴍʙᴇʀꜱʜɪᴘ ꜰᴏʀ ᴛʜᴇ ɴx ᴘʀᴇᴍɪᴜᴍ ɢʀᴏᴜᴘ, "
        "ᴘʟᴇᴀꜱᴇ ᴄʟɪᴄᴋ ᴛʜᴇ ʙᴜᴛᴛᴏɴ ʙᴇʟᴏᴡ ᴀɴᴅ "
        "ᴄʜᴏᴏꜱᴇ ʜᴏᴡ ᴍᴀɴʏ ᴍᴏɴᴛʜꜱ ᴏꜰ "
        "ᴍᴇᴍʙᴇʀꜱʜɪᴘ ʏᴏᴜ ᴡᴀɴᴛ\n\n"
        f"Price: ₹{price}\n"
        f"Duration: {days} Days\n\n"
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
            text + "\n\nPayment QR is not configured yet.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

# ================= PAID BUTTON =================

async def paid_button(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query
    await query.answer()

    context.user_data["waiting_screenshot"] = True

    await query.message.reply_text(
        "📸 Please send your payment screenshot here.\n\n"
        "Admin will verify your payment."
    )


# ================= SCREENSHOT =================

async def screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id == ADMIN_ID:
        return

    if not context.user_data.get("waiting_screenshot"):
        await update.message.reply_text(
            "Please click Buy VIP Subscription first."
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
            f"Amount expected: ₹{setting('price')}"
        ),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    await update.message.reply_text(
        "✅ Screenshot submitted successfully!\n"
        "Please wait for admin verification."
    )


# ================= APPROVE / REJECT =================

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

        start_time = now

        if old and old[0] > now and old[1] == 1:
            start_time = old[0]

        expiry = start_time + (days * 86400)

        cur.execute("""
            INSERT OR REPLACE INTO subscriptions
            (user_id, expires_at, active)
            VALUES (?, ?, 1)
        """, (user_id, expiry))

        cur.execute(
            "UPDATE payments SET status='approved' WHERE id=?",
            (payment_id,)
        )

        con.commit()
        con.close()

        try:
            invite = await context.bot.create_chat_invite_link(
                chat_id=CHANNEL_ID,
                expire_date=datetime.now(timezone.utc)
                + timedelta(minutes=10),
                member_limit=1
            )

            await context.bot.send_message(
                user_id,
                "🎉 Your payment has been approved!\n\n"
                f"Your VIP subscription is valid for {days} days.\n\n"
                "Join your Private VIP Channel using this link:\n"
                f"{invite.invite_link}\n\n"
                "⚠️ This link is for your use only."
            )

            await query.message.reply_text(
                f"✅ Payment #{payment_id} approved."
            )

        except Exception as e:

            await context.bot.send_message(
                user_id,
                "Payment approved, but invite link could not be created. "
                "Please contact admin."
            )

            await query.message.reply_text(
                f"Approval saved, but invite error: {e}"
            )

    else:

        cur.execute(
            "UPDATE payments SET status='rejected' WHERE id=?",
            (payment_id,)
        )

        con.commit()
        con.close()

        await context.bot.send_message(
            user_id,
            "❌ Your payment request was rejected.\n"
            "Please contact admin if you think this is a mistake."
        )

        await query.message.reply_text(
            f"❌ Payment #{payment_id} rejected."
        )


# ================= MY SUBSCRIPTION =================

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
            "You do not have an active VIP subscription."
        )
        return

    if row[0] <= int(time.time()):
        await query.message.reply_text(
            "Your VIP subscription has expired."
        )
        return

    expiry = datetime.fromtimestamp(
        row[0], tz=timezone.utc
    ).strftime("%d-%m-%Y %H:%M UTC")

    await query.message.reply_text(
        f"💎 Your VIP Subscription\n\nExpires: {expiry}"
    )


# ================= ADMIN PANEL =================

async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:
        return

    keyboard = [
        [
            InlineKeyboardButton(
                "📊 Statistics",
                callback_data="stats"
            )
        ]
    ]

    await update.message.reply_text(
        "👑 ADMIN PANEL\n\n"
        "Commands:\n"
        "/setprice 50\n"
        "/setdays 30\n"
        "/stats",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


# ================= STATISTICS =================

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:

        if update.callback_query:
            await update.callback_query.answer(
                "Not authorized!",
                show_alert=True
            )
        return

    if update.callback_query:
        await update.callback_query.answer()
        target = update.callback_query.message
    else:
        target = update.message

    con = db()
    cur = con.cursor()

    members = cur.execute(
        "SELECT COUNT(*) FROM subscriptions WHERE active=1"
    ).fetchone()[0]

    pending = cur.execute(
        "SELECT COUNT(*) FROM payments WHERE status='pending'"
    ).fetchone()[0]

    approved = cur.execute(
        "SELECT COUNT(*) FROM payments WHERE status='approved'"
    ).fetchone()[0]

    con.close()

    await target.reply_text(
        "📊 BOT STATISTICS\n\n"
        f"Active subscriptions: {members}\n"
        f"Pending payments: {pending}\n"
        f"Approved payments: {approved}\n"
        f"Current price: ₹{setting('price')}\n"
        f"Duration: {setting('days')} days"
    )


# ================= SET PRICE =================

async def setprice(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "ʜᴏᴡ ᴍᴜᴄʜ ᴘʀɪᴄᴇ ᴅᴏ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ꜱᴇᴛ : /setprice 50"
        )
        return

    try:
        price = float(context.args[0])

        if price <= 0:
            raise ValueError

    except ValueError:
        await update.message.reply_text(
            "Enter a valid positive price."
        )
        return

    save_setting("price", price)

    await update.message.reply_text(
        f"✅ Price updated to ₹{price}"
    )


# ================= SET DAYS =================

async def setdays(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if update.effective_user.id != ADMIN_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "ʜᴏᴡ ᴍᴀɴʏ ᴅᴀʏꜱ ᴅᴏ ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ꜱᴇᴛ: /setdays 30"
        )
        return

    try:
        days = int(context.args[0])

        if not 1 <= days <= 3650:
            raise ValueError

    except ValueError:
        await update.message.reply_text(
            "Enter days between 1 and 3650."
        )
        return

    save_setting("days", days)

    await update.message.reply_text(
        f"✅ Subscription duration updated to {days} days."
    )


# ================= EXPIRY CHECK =================

async def expiry_worker(application: Application):

    while True:

        try:
            now = int(time.time())

            con = db()
            cur = con.cursor()

            expired = cur.execute("""
                SELECT user_id FROM subscriptions
                WHERE active=1 AND expires_at<=?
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

                except Exception as e:
                    print("Expiry error:", e)

                cur.execute(
                    "UPDATE subscriptions SET active=0 WHERE user_id=?",
                    (user_id,)
                )

            con.commit()
            con.close()

        except Exception as e:
            print("Expiry worker error:", e)

        await asyncio.sleep(3600)


# ================= POST INIT =================

async def post_init(application: Application):
    application.create_task(expiry_worker(application))


# ================= MAIN =================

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

    print("NX Premium Subscription Bot Started!")

    app.run_polling()


if __name__ == "__main__":
    main()
