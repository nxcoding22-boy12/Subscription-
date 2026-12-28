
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

# =============== CONFIG ===============

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "9229548356"))
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "-1006090111791"))
QR_IMAGE_URL = os.getenv("QR_IMAGE_URL", "")
DB_PATH = os.getenv("DB_PATH", "/data/subscriptions.db")

os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)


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


def price_text():
    try:
        return f"{float(setting('price')):g}"
    except (ValueError, TypeError):
        return setting("price")


# =============== USER START ===============

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton(
            "💎 Buy VIP Subscription", callback_data="subscribe"
        )],
        [InlineKeyboardButton(
            "📅 My Subscription", callback_data="myplan"
        )]
    ]

    await update.message.reply_text(
        "👋 Welcome to VIP Subscription Bot!\n\n"
        "Get access to our Private VIP Channel.\n\n"
        "Choose an option:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


# =============== SUBSCRIPTION ===============

async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    price = price_text()
    days = setting("days")

    keyboard = [[
        InlineKeyboardButton(
            "📤 Submit Payment Screenshot",
            callback_data="paid"
        )
    ]]

    text = (
        "💎 VIP Subscription\n\n"
        f"Price: ₹{price}\n"
        f"Duration: {days} Days\n\n"
        "1. Scan the QR Code.\n"
        "2. Complete your payment.\n"
        "3. Submit your payment screenshot.\n\n"
        "Admin will verify your payment."
    )

    qr = setting("qr_file_id") or QR_IMAGE_URL

    if qr:
        await query.message.reply_photo(
            photo=qr,
            caption=text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
    else:
        await query.message.reply_text(
            text + "\n\n⚠️ Payment QR is not configured.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )


async def paid_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    context.user_data["waiting_screenshot"] = True

    await query.message.reply_text(
        "📸 Please send your payment screenshot here."
    )


# =============== PAYMENT SCREENSHOT ===============

async def screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    # Admin QR upload
    if user.id == ADMIN_ID:
        if context.user_data.get("admin_action") == "qr":
            photo_id = update.message.photo[-1].file_id

            save_setting("qr_file_id", photo_id)
            context.user_data.pop("admin_action", None)

            await update.message.reply_text(
                "✅ Payment QR successfully updated!"
            )
        return

    if not context.user_data.get("waiting_screenshot"):
        await update.message.reply_text(
            "Please click Buy VIP Subscription first."
        )
        return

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

    try:
        await context.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=photo_id,
            caption=(
                "💰 NEW PAYMENT REQUEST\n\n"
                f"Payment ID: {payment_id}\n"
                f"User ID: {user.id}\n"
                f"Username: @{user.username or 'None'}\n"
                f"Expected Amount: ₹{price_text()}\n\n"
                "Verify the actual payment before approving."
            ),
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

        await update.message.reply_text(
            "✅ Screenshot submitted!\n"
            "Please wait for admin verification."
        )

    except Exception:
        await update.message.reply_text(
            "Could not send your request to admin. Please try again."
        )


# =============== APPROVE / REJECT ===============

async def payment_action(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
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
        await query.message.reply_text("This payment is already processed.")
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

        expiry = start_time + days * 86400

        # Create invite before confirming approval
        try:
            invite = await context.bot.create_chat_invite_link(
                chat_id=CHANNEL_ID,
                expire_date=datetime.now(timezone.utc)
                + timedelta(minutes=10),
                member_limit=1
            )
        except Exception as e:
            con.close()
            await query.message.reply_text(
                "❌ Could not create invite link.\n"
                f"Check bot channel permissions.\nError: {e}"
            )
            return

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
            await context.bot.send_message(
                user_id,
                "🎉 Your payment has been approved!\n\n"
                f"Subscription: {days} days\n\n"
                "Join your Private VIP Channel:\n"
                f"{invite.invite_link}\n\n"
                "This invite link is for your use only."
            )
        except Exception as e:
            await query.message.reply_text(
                f"Payment approved, but user notification failed: {e}"
            )

        await query.message.reply_text(
            f"✅ Payment #{payment_id} approved."
        )

    elif action == "reject":
        cur.execute(
            "UPDATE payments SET status='rejected' WHERE id=?",
            (payment_id,)
        )

        con.commit()
        con.close()

        try:
            await context.bot.send_message(
                user_id,
                "❌ Your payment request was rejected.\n"
                "Please contact admin if you need help."
            )
        except Exception:
            pass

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

    if not row or not row[1] or row[0] <= int(time.time()):
        await query.message.reply_text(
            "You do not have an active VIP subscription."
        )
        return

    expiry = datetime.fromtimestamp(
        row[0], tz=timezone.utc
    ).strftime("%d-%m-%Y %H:%M UTC")

    await query.message.reply_text(
        f"💎 Your VIP Subscription\n\nExpires: {expiry}"
    )


# =============== ADMIN MENU ===============

async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    keyboard = [
        [
            InlineKeyboardButton("💰 Set Price", callback_data="edit_price"),
            InlineKeyboardButton("📅 Set Days", callback_data="edit_days")
        ],
        [
            InlineKeyboardButton("📊 Statistics", callback_data="stats"),
            InlineKeyboardButton("👥 Members", callback_data="members")
        ],
        [
            InlineKeyboardButton("⏳ Pending Payments", callback_data="pending")
        ],
        [
            InlineKeyboardButton("🖼️ Change QR", callback_data="change_qr")
        ]
    ]

    await update.message.reply_text(
        "👑 VIP ADMIN PANEL\n\n"
        f"Current Price: ₹{price_text()}\n"
        f"Duration: {setting('days')} Days",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def admin_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized!", show_alert=True)
        return

    await query.answer()
    action = query.data

    if action == "edit_price":
        context.user_data["admin_action"] = "price"
        await query.message.reply_text(
            "💰 Send the new price.\nExample: 50"
        )

    elif action == "edit_days":
        context.user_data["admin_action"] = "days"
        await query.message.reply_text(
            "📅 Send subscription duration in days.\nExample: 30"
        )

    elif action == "change_qr":
        context.user_data["admin_action"] = "qr"
        await query.message.reply_text(
            "🖼️ Send the new Payment QR as a photo."
        )

    elif action == "members":
        con = db()
        rows = con.execute("""
            SELECT user_id, expires_at
            FROM subscriptions
            WHERE active=1 AND expires_at>?
            ORDER BY expires_at DESC
            LIMIT 30
        """, (int(time.time()),)).fetchall()
        con.close()

        if not rows:
            await query.message.reply_text("No active members.")
            return

        result = "👥 ACTIVE VIP MEMBERS\n\n"

        for uid, expiry in rows:
            date = datetime.fromtimestamp(
                expiry, timezone.utc
            ).strftime("%d-%m-%Y")
            result += f"ID: {uid}\nExpiry: {date}\n\n"

        await query.message.reply_text(result)

    elif action == "pending":
        con = db()
        rows = con.execute("""
            SELECT id, user_id, username, screenshot
            FROM payments
            WHERE status='pending'
            ORDER BY id DESC LIMIT 20
        """).fetchall()
        con.close()

        if not rows:
            await query.message.reply_text("No pending payments.")
            return

        for pid, uid, username, photo_id in rows:
            keyboard = [[
                InlineKeyboardButton(
                    "✅ Approve", callback_data=f"approve:{pid}"
                ),
                InlineKeyboardButton(
                    "❌ Reject", callback_data=f"reject:{pid}"
                )
            ]]

            await context.bot.send_photo(
                chat_id=ADMIN_ID,
                photo=photo_id,
                caption=(
                    f"Payment ID: {pid}\n"
                    f"User ID: {uid}\n"
                    f"Username: @{username}"
                ),
                reply_markup=InlineKeyboardMarkup(keyboard)
            )


# =============== ADMIN TEXT INPUT ===============

async def admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    action = context.user_data.get("admin_action")

    if not action:
        return

    value = update.message.text.strip()

    if action == "price":
        try:
            price = float(value)
            if price <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "❌ Enter a valid positive price."
            )
            return

        save_setting("price", price)
        context.user_data.pop("admin_action", None)

        await update.message.reply_text(
            f"✅ Price updated to ₹{price:g}"
        )

    elif action == "days":
        try:
            days = int(value)
            if not 1 <= days <= 3650:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "❌ Enter days between 1 and 3650."
            )
            return

        save_setting("days", days)
        context.user_data.pop("admin_action", None)

        await update.message.reply_text(
            f"✅ Subscription duration updated to {days} days."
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

    members = cur.execute("""
        SELECT COUNT(*) FROM subscriptions
        WHERE active=1 AND expires_at>?
    """, (now,)).fetchone()[0]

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
        f"Current price: ₹{price_text()}\n"
        f"Duration: {setting('days')} days"
    )


# =============== EXPIRY WORKER ===============

async def expiry_worker(application: Application):
    while True:
        con = db()
        cur = con.cursor()

        expired = cur.execute("""
            SELECT user_id FROM subscriptions
            WHERE active=1 AND expires_at<=?
        """, (int(time.time()),)).fetchall()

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
                    "UPDATE subscriptions SET active=0 WHERE user_id=?",
                    (user_id,)
                )

                await application.bot.send_message(
                    user_id,
                    "Your VIP subscription has expired."
                )

            except Exception as e:
                print(f"Expiry error for {user_id}: {e}")

        con.commit()
        con.close()

        await asyncio.sleep(3600)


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
    app.add_handler(CommandHandler("setqrcode", setqrcode))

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
        CallbackQueryHandler(
            admin_buttons,
            pattern="^(edit_price|edit_days|change_qr|members|pending)$"
        )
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

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            admin_text
        )
    )

    print("Subscription Bot Started!")
    app.run_polling()


if __name__ == "__main__":
    main()
