import asyncio
import io
import os
import sqlite3
import urllib.parse
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
import qrcode

# ================= CONFIG =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")

DEFAULT_ADMIN_IDS = {9229548356}
env_admins = os.environ.get("ADMIN_IDS", "")
if env_admins.strip():
    ADMIN_IDS = {int(x.strip()) for x in env_admins.split(",") if x.strip().isdigit()}
else:
    ADMIN_IDS = DEFAULT_ADMIN_IDS

DEFAULT_CHANNEL_ID = "-1004388973437"
DB_PATH = "subscription_bot.db"
# ==========================================

router = Router()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            days INTEGER NOT NULL,
            description TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            plan_id INTEGER NOT NULL,
            utr TEXT,
            screenshot_file_id TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            user_id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL,
            expires_at TEXT NOT NULL
        )
    """)
    cur.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES ('channel_id', ?)",
        (DEFAULT_CHANNEL_ID,),
    )
    conn.commit()
    conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else default


def set_setting(key: str, value: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def make_upi_qr(upi_id: str, payee_name: str, amount: float, note: str) -> BufferedInputFile:
    params = {
        "pa": upi_id,
        "pn": payee_name,
        "am": f"{amount:.2f}",
        "cu": "INR",
        "tn": note,
    }
    upi_url = "upi://pay?" + urllib.parse.urlencode(params)
    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(upi_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return BufferedInputFile(buf.read(), filename="upi_qr.png")


# ================= FSM STATES =================
class AdminStates(StatesGroup):
    waiting_channel_id = State()
    waiting_upi_id = State()
    waiting_plan_name = State()
    waiting_plan_price = State()
    waiting_plan_days = State()
    waiting_plan_desc = State()


class PurchaseStates(StatesGroup):
    waiting_screenshot = State()
    waiting_utr = State()


# ================= KEYBOARDS =================
def user_main_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="💎 Subscription Plans", callback_data="view_plans"))
    kb.row(InlineKeyboardButton(text="👤 My Plan", callback_data="my_plan"))
    return kb.as_markup()


def admin_panel_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="📢 Set Channel ID", callback_data="adm_set_channel"))
    kb.row(InlineKeyboardButton(text="💳 Set UPI ID", callback_data="adm_set_upi"))
    kb.row(InlineKeyboardButton(text="➕ Add New Plan", callback_data="adm_add_plan"))
    kb.row(InlineKeyboardButton(text="📋 View Plans", callback_data="adm_list_plans"))
    kb.row(InlineKeyboardButton(text="📊 Stats", callback_data="adm_stats"))
    return kb.as_markup()


# ================= USER COMMANDS =================
@router.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "👋 **Welcome to Channel Subscription Bot!**\n\n"
        "Yahan se aap hamare private channel ka subscription le sakte hain.\n"
        "Niche diye gaye options ka use karein:",
        reply_markup=user_main_kb(),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "view_plans")
async def cb_view_plans(callback: CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, name, price, days, description FROM plans ORDER BY id ASC")
    plans = cur.fetchall()
    conn.close()

    if not plans:
        await callback.message.answer("❌ Abhi koi plan available nahi hai.")
        await callback.answer()
        return

    kb = InlineKeyboardBuilder()
    text = "💎 **Available Subscription Plans:**\n\n"
    for pid, name, price, days, desc in plans:
        desc_line = f"\n_{desc}_" if desc and desc.lower() != "none" else ""
        text += f"• **{name}** — ₹{price:g} / {days} days{desc_line}\n\n"
        kb.row(InlineKeyboardButton(text=f"Buy {name} (₹{price:g})", callback_data=f"buy_plan:{pid}"))

    await callback.message.answer(text, reply_markup=kb.as_markup(), parse_mode="Markdown")
    await callback.answer()


@router.callback_query(F.data.startswith("buy_plan:"))
async def cb_buy_plan(callback: CallbackQuery, state: FSMContext):
    plan_id = int(callback.data.split(":")[1])
    upi_id = get_setting("upi_id", "")
    channel_id = get_setting("channel_id", "")

    if not upi_id:
        await callback.message.answer("⚠️ Admin ne abhi UPI ID set nahi ki hai.")
        await callback.answer()
        return
    if not channel_id:
        await callback.message.answer("⚠️ Admin ne abhi Channel ID set nahi ki hai.")
        await callback.answer()
        return

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, name, price, days FROM plans WHERE id = ?", (plan_id,))
    plan = cur.fetchone()
    conn.close()

    if not plan:
        await callback.message.answer("❌ Plan nahi mila.")
        await callback.answer()
        return

    _, name, price, days = plan
    await state.update_data(plan_id=plan_id, plan_name=name, price=price, days=days)
    await state.set_state(PurchaseStates.waiting_screenshot)

    qr_photo = make_upi_qr(
        upi_id=upi_id,
        payee_name="ChannelSubscription",
        amount=price,
        note=f"{name}-{callback.from_user.id}",
    )

    await callback.message.answer_photo(
        photo=qr_photo,
        caption=(
            f"🧾 **Plan Selected:** {name}\n"
            f"💰 **Amount:** ₹{price:g}\n"
            f"⏳ **Validity:** {days} days\n"
            f"🏦 **UPI ID:** `{upi_id}`\n\n"
            "1️⃣ Upar diya gaya QR scan karke ya UPI ID par payment karein.\n"
            "2️⃣ Payment ka **Screenshot** yahan send karein."
        ),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(PurchaseStates.waiting_screenshot, F.photo)
async def on_payment_screenshot(message: Message, state: FSMContext):
    photo_id = message.photo[-1].file_id
    await state.update_data(screenshot_file_id=photo_id)
    await state.set_state(PurchaseStates.waiting_utr)
    await message.answer("🔢 Ab apna **12-digit UTR / Transaction ID** enter karein:")


@router.message(PurchaseStates.waiting_screenshot)
async def on_invalid_screenshot(message: Message):
    await message.answer("❌ Kripya payment ka **photo/screenshot** send karein.")


@router.message(PurchaseStates.waiting_utr, F.text)
async def on_payment_utr(message: Message, state: FSMContext, bot: Bot):
    utr = message.text.strip()
    data = await state.get_data()
    await state.clear()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO payments (user_id, username, plan_id, utr, screenshot_file_id, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """,
        (
            message.from_user.id,
            message.from_user.username or message.from_user.full_name,
            data["plan_id"],
            utr,
            data["screenshot_file_id"],
            utc_now().isoformat(),
        ),
    )
    payment_id = cur.lastrowid
    conn.commit()
    conn.close()

    await message.answer(
        "✅ **Payment request submit ho gayi hai!**\n"
        "Admin ke approve karte hi aapko channel ka invite link mil jayega.",
        parse_mode="Markdown",
    )

    adm_kb = InlineKeyboardBuilder()
    adm_kb.row(
        InlineKeyboardButton(text="✅ Approve", callback_data=f"pay_approve:{payment_id}"),
        InlineKeyboardButton(text="❌ Reject", callback_data=f"pay_reject:{payment_id}"),
    )

    user_tag = f"@{message.from_user.username}" if message.from_user.username else str(message.from_user.id)
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_photo(
                chat_id=admin_id,
                photo=data["screenshot_file_id"],
                caption=(
                    f"🆕 **New Payment Request #{payment_id}**\n"
                    f"👤 **User:** {user_tag} (`{message.from_user.id}`)\n"
                    f"📦 **Plan:** {data['plan_name']} (₹{data['price']:g} / {data['days']}d)\n"
                    f"🔢 **UTR:** `{utr}`"
                ),
                reply_markup=adm_kb.as_markup(),
                parse_mode="Markdown",
            )
        except Exception:
            pass


@router.callback_query(F.data == "my_plan")
async def cb_my_plan(callback: CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT s.expires_at, p.name
        FROM subscriptions s
        JOIN plans p ON s.plan_id = p.id
        WHERE s.user_id = ?
        """,
        (callback.from_user.id,),
    )
    row = cur.fetchone()
    conn.close()

    if not row:
        await callback.message.answer("ℹ️ Aapka koi active subscription nahi hai.")
    else:
        expires_at, plan_name = row
        await callback.message.answer(
            f"👤 **Active Subscription**\n\n"
            f"📦 **Plan:** {plan_name}\n"
            f"🗓 **Valid Till (UTC):** `{expires_at}`",
            parse_mode="Markdown",
        )
    await callback.answer()


# ================= ADMIN PANEL =================
@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer(
        f"🛠 **Admin Panel**\n\n"
        f"• Channel ID: `{get_setting('channel_id', 'Not Set')}`\n"
        f"• UPI ID: `{get_setting('upi_id', 'Not Set')}`",
        reply_markup=admin_panel_kb(),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "adm_set_channel")
async def cb_adm_set_channel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_channel_id)
    await callback.message.answer(
        "📢 Apne private/public **Channel ID** bhejein (e.g. `-1004388973437`).\n"
        "_Note: Bot us channel mein Admin hona chahiye with Invite Users permission._",
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(AdminStates.waiting_channel_id)
async def save_channel_id(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    set_setting("channel_id", message.text.strip())
    await state.clear()
    await message.answer("✅ Channel ID save ho gayi!")


@router.callback_query(F.data == "adm_set_upi")
async def cb_adm_set_upi(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_upi_id)
    await callback.message.answer("💳 Apni **UPI ID** bhejein (e.g. `username@okaxis`):", parse_mode="Markdown")
    await callback.answer()


@router.message(AdminStates.waiting_upi_id)
async def save_upi_id(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    set_setting("upi_id", message.text.strip())
    await state.clear()
    await message.answer("✅ UPI ID save ho gayi!")


@router.callback_query(F.data == "adm_add_plan")
async def cb_adm_add_plan(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_plan_name)
    await callback.message.answer("➕ **Plan Name** likhein (e.g. `Monthly VIP`):", parse_mode="Markdown")
    await callback.answer()


@router.message(AdminStates.waiting_plan_name)
async def plan_name_step(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip())
    await state.set_state(AdminStates.waiting_plan_price)
    await message.answer("💰 **Plan Price (INR)** likhein (e.g. `199`):", parse_mode="Markdown")


@router.message(AdminStates.waiting_plan_price)
async def plan_price_step(message: Message, state: FSMContext):
    try:
        price = float(message.text.strip())
    except ValueError:
        await message.answer("❌ Valid number daalein (e.g. `199`).")
        return
    await state.update_data(price=price)
    await state.set_state(AdminStates.waiting_plan_days)
    await message.answer("⏳ **Validity (Days)** likhein (e.g. `30`):", parse_mode="Markdown")


@router.message(AdminStates.waiting_plan_days)
async def plan_days_step(message: Message, state: FSMContext):
    try:
        days = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Valid days number daalein (e.g. `30`).")
        return
    await state.update_data(days=days)
    await state.set_state(AdminStates.waiting_plan_desc)
    await message.answer("📝 **Extra description** likhein ya `none` bhejein:", parse_mode="Markdown")


@router.message(AdminStates.waiting_plan_desc)
async def plan_desc_step(message: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO plans (name, price, days, description) VALUES (?, ?, ?, ?)",
        (data["name"], data["price"], data["days"], message.text.strip()),
    )
    conn.commit()
    conn.close()
    await message.answer(f"✅ Plan **{data['name']}** add ho gaya!", parse_mode="Markdown")


@router.callback_query(F.data == "adm_list_plans")
async def cb_adm_list_plans(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, name, price, days FROM plans")
    rows = cur.fetchall()
    conn.close()

    if not rows:
        await callback.message.answer("Koi plan nahi mila.")
    else:
        txt = "📋 **Plans:**\n" + "\n".join(
            f"#{r[0]} — {r[1]} | ₹{r[2]:g} | {r[3]} days" for r in rows
        )
        await callback.message.answer(txt)
    await callback.answer()


@router.callback_query(F.data == "adm_stats")
async def cb_adm_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM payments WHERE status = 'approved'")
    approved = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM payments WHERE status = 'pending'")
    pending = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM subscriptions")
    subs = cur.fetchone()[0]
    conn.close()
    await callback.message.answer(
        f"📊 **Bot Statistics**\n\n"
        f"• Approved Payments: `{approved}`\n"
        f"• Pending Payments: `{pending}`\n"
        f"• Active Subscriptions: `{subs}`",
        parse_mode="Markdown",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("pay_approve:"))
async def cb_pay_approve(callback: CallbackQuery, bot: Bot):
    if not is_admin(callback.from_user.id):
        return
    payment_id = int(callback.data.split(":")[1])

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT py.user_id, py.plan_id, py.status, pl.days, pl.name
        FROM payments py
        JOIN plans pl ON py.plan_id = pl.id
        WHERE py.id = ?
        """,
        (payment_id,),
    )
    row = cur.fetchone()
    if not row:
        conn.close()
        await callback.answer("Payment nahi mila.", show_alert=True)
        return

    user_id, plan_id, status, days, plan_name = row
    if status != "pending":
        conn.close()
        await callback.answer(f"Already {status}.", show_alert=True)
        return

    expires_at = (utc_now() + timedelta(days=days)).isoformat()
    cur.execute("UPDATE payments SET status = 'approved' WHERE id = ?", (payment_id,))
    cur.execute(
        """
        INSERT INTO subscriptions (user_id, plan_id, expires_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET plan_id = excluded.plan_id, expires_at = excluded.expires_at
        """,
        (user_id, plan_id, expires_at),
    )
    conn.commit()
    conn.close()

    channel_id = int(get_setting("channel_id", DEFAULT_CHANNEL_ID))
    invite = await bot.create_chat_invite_link(
        chat_id=channel_id,
        member_limit=1,
        name=f"sub_{user_id}_{payment_id}",
    )

    await bot.send_message(
        chat_id=user_id,
        text=(
            f"🎉 **Payment Approved!**\n\n"
            f"Aapka **{plan_name}** ({days} days) activate ho gaya hai.\n"
            f"🔗 **Channel Join Link (1-time use):** {invite.invite_link}"
        ),
        parse_mode="Markdown",
    )
    await callback.message.edit_caption(
        caption=(callback.message.caption or "") + f"\n\n✅ **APPROVED** by {callback.from_user.id}",
        parse_mode="Markdown",
    )
    await callback.answer("Approved & invite link sent!")


@router.callback_query(F.data.startswith("pay_reject:"))
async def cb_pay_reject(callback: CallbackQuery, bot: Bot):
    if not is_admin(callback.from_user.id):
        return
    payment_id = int(callback.data.split(":")[1])

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT user_id, status FROM payments WHERE id = ?", (payment_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        await callback.answer("Payment nahi mila.", show_alert=True)
        return

    user_id, status = row
    if status != "pending":
        conn.close()
        await callback.answer(f"Already {status}.", show_alert=True)
        return

    cur.execute("UPDATE payments SET status = 'rejected' WHERE id = ?", (payment_id,))
    conn.commit()
    conn.close()

    await bot.send_message(
        chat_id=user_id,
        text="❌ **Payment Rejected:** Kripya sahi payment screenshot aur valid UTR number ke saath dobara try karein.",
        parse_mode="Markdown",
    )
    await callback.message.edit_caption(
        caption=(callback.message.caption or "") + f"\n\n❌ **REJECTED** by {callback.from_user.id}",
        parse_mode="Markdown",
    )
    await ca
