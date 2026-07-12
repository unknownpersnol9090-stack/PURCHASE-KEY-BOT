from __future__ import annotations

import asyncio
import html as html_module
import logging
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


def esc(s: object) -> str:
    """Escape special HTML characters so dynamic data never breaks parse_mode='HTML'."""
    return html_module.escape(str(s) if s is not None else "")


# ----------------------------- CONFIG ---------------------------------

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
UPI_ID = os.getenv("UPI_ID", "").strip()
QR_PHOTO = os.getenv("QR_PHOTO", "").strip()
DB_PATH = os.getenv("DB_PATH", "bot/bot_shop.db")
BOT_USERNAME = os.getenv("BOT_USERNAME", "").lstrip("@").strip()

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is required")
if not ADMIN_ID:
    raise RuntimeError("ADMIN_ID is required")
if not UPI_ID:
    raise RuntimeError("UPI_ID is required")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("key_shop_bot")

PRODUCTS_DEFAULT = {
    "INFINITE_LOADER": {
        "label": "INFINITE LOADER",
        "plans": {"5hr": 30, "1Day": 50, "3Days": 120, "Week": 250, "Month": 500, "60Days": 700},
        "template": "",
        "apk_link": "",
    },
    "DRACO": {
        "label": "DRACO",
        "plans": {"1Day": 50, "3Days": 120, "Week": 250, "Month": 450, "60Days": 650},
        "template": "",
        "apk_link": "",
    },
    "ARUIX_DOS_KEY": {
        "label": "ARUIX DOS Key",
        "plans": {"6hr": 25, "12hr": 45, "1Day": 90, "3Days": 240, "Week": 500, "Month": 1200},
        "template": "",
        "apk_link": "",
    },
    "WINIOS": {
        "label": "WINIOS",
        "plans": {"1Day": 120, "Week": 450, "Month": 700},
        "template": "",
        "apk_link": "",
    },
}

# ----------------------------- DB -------------------------------------

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS products (
    id       TEXT PRIMARY KEY,
    label    TEXT NOT NULL,
    template TEXT NOT NULL DEFAULT '',
    apk_link TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS plans (
    product_id TEXT    NOT NULL,
    plan_name  TEXT    NOT NULL,
    price      INTEGER NOT NULL,
    PRIMARY KEY (product_id, plan_name),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS stock (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT    NOT NULL,
    plan_name  TEXT    NOT NULL,
    key_value  TEXT    NOT NULL,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS orders (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            INTEGER NOT NULL,
    username           TEXT,
    product_id         TEXT    NOT NULL,
    plan_name          TEXT    NOT NULL,
    price              INTEGER NOT NULL,
    status             TEXT    NOT NULL,
    screenshot_file_id TEXT,
    key_value          TEXT,
    created_at         INTEGER NOT NULL,
    updated_at         INTEGER NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS settings (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    first_seen INTEGER NOT NULL
);
"""


def now_ts() -> int:
    return int(time.time())


class DB:
    def __init__(self, path: str):
        import os as _os
        _os.makedirs(_os.path.dirname(path) if _os.path.dirname(path) else ".", exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._seed()

    def _seed(self) -> None:
        for pid, p in PRODUCTS_DEFAULT.items():
            self.conn.execute(
                "INSERT OR IGNORE INTO products(id, label, template, apk_link) VALUES(?,?,?,?)",
                (pid, p["label"], p["template"], p["apk_link"]),
            )
            for plan, price in p["plans"].items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO plans(product_id, plan_name, price) VALUES(?,?,?)",
                    (pid, plan, price),
                )
        self.conn.commit()

    def get_products(self) -> List[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM products ORDER BY rowid").fetchall()

    def get_product(self, product_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()

    def get_plans(self, product_id: str) -> List[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM plans WHERE product_id=? ORDER BY price ASC", (product_id,)
        ).fetchall()

    def set_plan_price(self, product_id: str, plan_name: str, price: int) -> None:
        self.conn.execute(
            "INSERT INTO plans(product_id, plan_name, price) VALUES(?,?,?) "
            "ON CONFLICT(product_id, plan_name) DO UPDATE SET price=excluded.price",
            (product_id, plan_name, price),
        )
        self.conn.commit()

    def set_template(self, product_id: str, template: str) -> None:
        self.conn.execute("UPDATE products SET template=? WHERE id=?", (template, product_id))
        self.conn.commit()

    def set_apk_link(self, product_id: str, apk_link: str) -> None:
        self.conn.execute("UPDATE products SET apk_link=? WHERE id=?", (apk_link, product_id))
        self.conn.commit()

    def add_keys(self, product_id: str, plan_name: str, keys: List[str]) -> int:
        count = 0
        for k in keys:
            kv = k.strip()
            if not kv:
                continue
            self.conn.execute(
                "INSERT INTO stock(product_id, plan_name, key_value, created_at) VALUES(?,?,?,?)",
                (product_id, plan_name, kv, now_ts()),
            )
            count += 1
        self.conn.commit()
        return count

    def stock_count(self, product_id: str, plan_name: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS c FROM stock WHERE product_id=? AND plan_name=?",
            (product_id, plan_name),
        ).fetchone()
        return int(row["c"] if row else 0)

    def take_key(self, product_id: str, plan_name: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT id, key_value FROM stock WHERE product_id=? AND plan_name=? ORDER BY id ASC LIMIT 1",
            (product_id, plan_name),
        ).fetchone()
        if not row:
            return None
        self.conn.execute("DELETE FROM stock WHERE id=?", (row["id"],))
        self.conn.commit()
        return row["key_value"]

    def create_order(self, user_id: int, username: str, product_id: str,
                     plan_name: str, price: int, screenshot_file_id: Optional[str]) -> int:
        ts = now_ts()
        cur = self.conn.execute(
            "INSERT INTO orders(user_id, username, product_id, plan_name, price, status, "
            "screenshot_file_id, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (user_id, username, product_id, plan_name, price, "WAITING", screenshot_file_id, ts, ts),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def set_order_status(self, order_id: int, status: str, key_value: Optional[str] = None) -> None:
        self.conn.execute(
            "UPDATE orders SET status=?, key_value=?, updated_at=? WHERE id=?",
            (status, key_value, now_ts(), order_id),
        )
        self.conn.commit()

    def get_order(self, order_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()

    def get_orders_by_user(self, user_id: int) -> List[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM orders WHERE user_id=? ORDER BY id DESC", (user_id,)
        ).fetchall()

    def get_pending_orders(self) -> List[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM orders WHERE status='WAITING' ORDER BY id ASC"
        ).fetchall()

    def get_setting(self, k: str, default: str = "") -> str:
        row = self.conn.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return row["v"] if row else default

    def set_setting(self, k: str, v: str) -> None:
        self.conn.execute(
            "INSERT INTO settings(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (k, v),
        )
        self.conn.commit()

    def rename_product(self, product_id: str, new_label: str) -> None:
        self.conn.execute("UPDATE products SET label=? WHERE id=?", (new_label, product_id))
        self.conn.commit()

    def add_product(self, product_id: str, label: str) -> bool:
        try:
            self.conn.execute(
                "INSERT INTO products(id, label, template, apk_link) VALUES(?,?,?,?)",
                (product_id, label, "", ""),
            )
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def delete_plan(self, product_id: str, plan_name: str) -> None:
        self.conn.execute(
            "DELETE FROM plans WHERE product_id=? AND plan_name=?", (product_id, plan_name)
        )
        self.conn.execute(
            "DELETE FROM stock WHERE product_id=? AND plan_name=?", (product_id, plan_name)
        )
        self.conn.commit()

    def rename_plan(self, product_id: str, old_name: str, new_name: str) -> bool:
        try:
            self.conn.execute(
                "UPDATE plans SET plan_name=? WHERE product_id=? AND plan_name=?",
                (new_name, product_id, old_name),
            )
            self.conn.execute(
                "UPDATE stock SET plan_name=? WHERE product_id=? AND plan_name=?",
                (new_name, product_id, old_name),
            )
            self.conn.commit()
            return True
        except Exception:
            return False

    def delete_product(self, product_id: str) -> None:
        self.conn.execute("DELETE FROM products WHERE id=?", (product_id,))
        self.conn.commit()

    def add_user(self, user_id: int, username: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO users(user_id, username, first_seen) VALUES(?,?,?)",
            (user_id, username, now_ts()),
        )
        self.conn.execute(
            "UPDATE users SET username=? WHERE user_id=?",
            (username, user_id),
        )
        self.conn.commit()

    def get_all_users(self) -> List[sqlite3.Row]:
        return self.conn.execute("SELECT user_id FROM users").fetchall()


db = DB(DB_PATH)

# ----------------------------- STATE ----------------------------------

user_state: Dict[int, Dict[str, Any]] = {}


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def get_state(user_id: int) -> Dict[str, Any]:
    return user_state.setdefault(user_id, {})


def clear_state(user_id: int) -> None:
    user_state.pop(user_id, None)


# ----------------------------- HELPERS --------------------------------

def money(n: int) -> str:
    return f"₹{n}"


async def safe_delete(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int) -> None:
    """Silently delete a message — ignores any errors."""
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


# ----------------------------- KEYBOARDS ------------------------------

def product_keyboard(show_admin: bool = False) -> InlineKeyboardMarkup:
    rows = []
    for p in db.get_products():
        rows.append([InlineKeyboardButton(f"🛒 {p['label']}", callback_data=f"prod:{p['id']}")])
    rows.append([
        InlineKeyboardButton("🧾 My Orders", callback_data="history"),
    ])
    if show_admin:
        rows.append([InlineKeyboardButton("👨‍💼 Owner Panel", callback_data="admin")])
    return InlineKeyboardMarkup(rows)


def plans_keyboard(product_id: str) -> InlineKeyboardMarkup:
    rows = []
    for pl in db.get_plans(product_id):
        stock = db.stock_count(product_id, pl["plan_name"])
        if stock <= 0:
            continue
        label = f"⏱ {pl['plan_name']}  —  {money(pl['price'])}"
        rows.append([InlineKeyboardButton(label, callback_data=f"buy:{product_id}:{pl['plan_name']}")])
    rows.append([InlineKeyboardButton("⬅️ Back to Menu", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def menu_button() -> InlineKeyboardMarkup:
    """Single 'Main Menu' button for customer messages."""
    return InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Main Menu", callback_data="home")]])


def payment_keyboard(product_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Back", callback_data=f"prod:{product_id}")],
        [InlineKeyboardButton("🏠 Main Menu", callback_data="home")],
    ])


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 View Stocks",      callback_data="adm:stocks")],
        [InlineKeyboardButton("📋 Pending Orders",   callback_data="adm:pending")],
        [InlineKeyboardButton("➕ Add Single Key",   callback_data="adm:addkey"),
         InlineKeyboardButton("📥 Add Bulk Keys",    callback_data="adm:bulkkeys")],
        [InlineKeyboardButton("🆕 Add New Product",  callback_data="adm:addproduct")],
        [InlineKeyboardButton("✏️ Rename Product",   callback_data="adm:rename"),
         InlineKeyboardButton("🗑 Delete Product",   callback_data="adm:delproduct")],
        [InlineKeyboardButton("📐 Manage Plans",     callback_data="adm:plans")],
        [InlineKeyboardButton("📝 Set Template",     callback_data="adm:template"),
         InlineKeyboardButton("🔗 Set APK Link",     callback_data="adm:apk")],
        [InlineKeyboardButton("🖼 Set QR Photo",     callback_data="adm:qr"),
         InlineKeyboardButton("🏦 Set UPI ID",       callback_data="adm:upi")],
        [InlineKeyboardButton("📢 Broadcast",        callback_data="adm:broadcast")],
        [InlineKeyboardButton("⬅️ Home",             callback_data="home")],
    ])


def plan_manager_keyboard(product_id: str) -> InlineKeyboardMarkup:
    """Full plan editor — edit price, rename, delete, add new."""
    rows = []
    for pl in db.get_plans(product_id):
        pn = pl["plan_name"]
        rows.append([
            InlineKeyboardButton(f"⏱ {pn}  ₹{pl['price']}", callback_data=f"admplinfo:{product_id}:{pn}"),
        ])
        rows.append([
            InlineKeyboardButton("💰 Price",    callback_data=f"admplprice:{product_id}:{pn}"),
            InlineKeyboardButton("✏️ Rename",   callback_data=f"admplname:{product_id}:{pn}"),
            InlineKeyboardButton("🗑 Delete",   callback_data=f"admpldelask:{product_id}:{pn}"),
        ])
    rows.append([InlineKeyboardButton("➕ Add New Plan", callback_data=f"admplnew:{product_id}")])
    rows.append([InlineKeyboardButton("⬅️ Back to Panel", callback_data="admin")])
    return InlineKeyboardMarkup(rows)


def product_select_keyboard(prefix: str) -> InlineKeyboardMarkup:
    rows = []
    for p in db.get_products():
        rows.append([InlineKeyboardButton(p["label"], callback_data=f"{prefix}:{p['id']}")])
    rows.append([InlineKeyboardButton("⬅️ Back", callback_data="admin")])
    return InlineKeyboardMarkup(rows)


def plan_select_keyboard(product_id: str, prefix: str = "admplan") -> InlineKeyboardMarkup:
    rows = []
    for pl in db.get_plans(product_id):
        rows.append([
            InlineKeyboardButton(
                f"{pl['plan_name']} — {money(pl['price'])}",
                callback_data=f"{prefix}:{product_id}:{pl['plan_name']}",
            )
        ])
    rows.append([InlineKeyboardButton("⬅️ Back", callback_data="admin")])
    return InlineKeyboardMarkup(rows)


def pending_order_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Approve", callback_data=f"ord:approve:{order_id}"),
        InlineKeyboardButton("❌ Reject",  callback_data=f"ord:reject:{order_id}"),
    ]])


def after_action_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("📋 Next Pending", callback_data="adm:pending"),
        InlineKeyboardButton("⬅️ Panel",        callback_data="admin"),
    ]])


def format_product_block(product_id: str) -> str:
    p = db.get_product(product_id)
    if not p:
        return ""
    lines = [
        "╔═══════════════════╗",
        f"  🎮  <b>{esc(p['label'])}</b>",
        "╚═══════════════════╝\n",
        "📦 <b>Available Plans:</b>\n",
    ]
    has_stock = False
    for pl in db.get_plans(product_id):
        stock = db.stock_count(product_id, pl["plan_name"])
        if stock > 0:
            lines.append(f"  ▶️  <b>{esc(pl['plan_name'])}</b>  —  {esc(money(pl['price']))}")
            lines.append(f"       📊 <i>Stock: {stock} keys</i>\n")
            has_stock = True
    if not has_stock:
        lines.append("  ❌ <i>No stock available right now.</i>")
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append("👇 <i>Tap a plan to purchase</i>")
    return "\n".join(lines)


# ----------------------------- BOT FLOW --------------------------------

async def send_home(update: Update, context: ContextTypes.DEFAULT_TYPE,
                    edit: bool = False, query=None) -> None:
    """Send (or edit-in-place) the main product menu. Auto-deletes old menu messages."""
    uid = update.effective_user.id
    chat_id = update.effective_chat.id
    st = get_state(uid)
    show_adm = is_admin(uid)

    text = (
        "╔═══════════════════╗\n"
        "  🛍️  <b>K E Y   S H O P</b>  🛍️\n"
        "╚═══════════════════╝\n\n"
        "👋 <b>Welcome!</b> Pick a product below.\n"
        "✨ <i>Only plans with stock are shown.</i>\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📸 After payment, send your <b>screenshot</b> here.\n"
        "⚡ <i>Key delivered instantly after approval!</i>"
    )
    kb = product_keyboard(show_admin=show_adm)

    if edit and query:
        try:
            await query.edit_message_text(text=text, reply_markup=kb, parse_mode="HTML")
            st["menu_msg_id"] = query.message.message_id
            return
        except Exception:
            # Message might be a photo — can't edit; delete and resend
            await safe_delete(context, chat_id, query.message.message_id)

    # Delete previous menu message for a clean interface
    old_id = st.get("menu_msg_id")
    if old_id:
        await safe_delete(context, chat_id, old_id)

    msg = await context.bot.send_message(
        chat_id=chat_id, text=text, reply_markup=kb, parse_mode="HTML"
    )
    st["menu_msg_id"] = msg.message_id


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    db.add_user(uid, update.effective_user.username or "")
    clear_state(uid)
    await send_home(update, context)


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear_state(update.effective_user.id)
    await send_home(update, context)


async def history_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    rows = db.get_orders_by_user(uid)

    if not rows:
        await update.effective_message.reply_text(
            "╔═══════════════════╗\n"
            "  🧾  <b>MY ORDERS</b>\n"
            "╚═══════════════════╝\n\n"
            "📭 <i>You have no purchase history yet.</i>\n\n"
            "👇 <i>Start shopping to see your orders here!</i>",
            parse_mode="HTML",
            reply_markup=menu_button(),
        )
        return

    lines = [
        "╔═══════════════════╗",
        "  🧾  <b>MY ORDERS</b>",
        "╚═══════════════════╝\n",
    ]
    for r in rows[:20]:
        p = db.get_product(r["product_id"])
        label = p["label"] if p else r["product_id"]
        status_map = {
            "WAITING":  ("⏳", "Pending"),
            "APPROVED": ("✅", "Approved"),
            "REJECTED": ("❌", "Rejected"),
        }
        s_emoji, s_text = status_map.get(r["status"], ("❓", r["status"]))
        lines.append(
            f"{s_emoji} <b>Order #{r['id']}</b>\n"
            f"   🎮 {esc(label)}  ·  ⏱ {esc(r['plan_name'])}\n"
            f"   💰 {esc(money(r['price']))}  ·  <i>{s_text}</i>\n"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append(f"📊 <i>Showing {min(len(rows), 20)} of {len(rows)} orders</i>")

    await update.effective_message.reply_text(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=menu_button(),
    )


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    uid = query.from_user.id
    st = get_state(uid)

    # ── Navigation ──────────────────────────────────────────────────────
    if data == "home":
        clear_state(uid)
        await send_home(update, context, edit=True, query=query)
        return

    if data == "history":
        await history_command(update, context)
        return

    if data == "admin":
        if not is_admin(uid):
            await query.answer("🚫 Owner panel is restricted.", show_alert=True)
            return
        await query.edit_message_text(
            "╔═══════════════════╗\n"
            "  👨‍💼  <b>OWNER PANEL</b>  👨‍💼\n"
            "╚═══════════════════╝\n\n"
            "⚡ <i>Select an action below:</i>",
            reply_markup=admin_keyboard(),
            parse_mode="HTML",
        )
        return

    # ── Product / Plan selection ────────────────────────────────────────
    if data.startswith("prod:"):
        _, pid = data.split(":", 1)
        p = db.get_product(pid)
        if not p:
            await query.edit_message_text("Product not found.")
            return
        text = format_product_block(pid)
        await query.edit_message_text(text=text, reply_markup=plans_keyboard(pid), parse_mode="HTML")
        return

    if data.startswith("buy:"):
        _, pid, plan_name = data.split(":", 2)
        p = db.get_product(pid)
        if not p:
            await query.edit_message_text("Product not found.")
            return
        plans = {r["plan_name"]: r["price"] for r in db.get_plans(pid)}
        if plan_name not in plans:
            await query.edit_message_text("Plan not found.")
            return
        stock = db.stock_count(pid, plan_name)
        if stock <= 0:
            await query.edit_message_text("Out of stock. Please choose another plan.")
            return
        price = plans[plan_name]
        st.clear()
        st.update({"action": "waiting_payment_screenshot", "product_id": pid,
                   "plan_name": plan_name, "price": price})

        current_upi = db.get_setting("UPI_ID", UPI_ID)
        current_qr = db.get_setting("QR_PHOTO", QR_PHOTO)

        caption = (
            f"╔═══════════════════╗\n"
            f"  💳  <b>PAYMENT PAGE</b>  💳\n"
            f"╚═══════════════════╝\n\n"
            f"🎮 <b>{esc(p['label'])}</b>\n"
            f"⏱ Plan: <b>{esc(plan_name)}</b>\n"
            f"💰 Amount: <b>{esc(money(price))}</b>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🏦 <b>Pay via UPI ID:</b>\n"
            f"<code>{esc(current_upi)}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📸 <b>Send your payment screenshot</b> after paying.\n"
            f"⚡ <i>Key will be delivered instantly after approval!</i>\n\n"
            f"🔒 <i>Your order is safe &amp; secure.</i>"
        )
        back_kb = payment_keyboard(pid)

        # Delete the old menu message so chat stays clean
        old_id = st.get("menu_msg_id")
        if old_id:
            await safe_delete(context, query.message.chat_id, old_id)

        if current_qr:
            try:
                msg = await context.bot.send_photo(
                    chat_id=query.message.chat_id,
                    photo=current_qr,
                    caption=caption,
                    reply_markup=back_kb,
                    parse_mode="HTML",
                )
                st["payment_msg_id"] = msg.message_id
                return
            except Exception:
                pass  # fall through to text

        msg = await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=caption,
            reply_markup=back_kb,
            parse_mode="HTML",
        )
        st["payment_msg_id"] = msg.message_id
        return

    # ── Admin: View Stocks ─────────────────────────────────────────────
    if data == "adm:stocks" and is_admin(uid):
        lines = [
            "╔═══════════════════╗",
            "  📦  <b>STOCK LEVELS</b>",
            "╚═══════════════════╝\n",
        ]
        for p in db.get_products():
            lines.append(f"🎮 <b>{esc(p['label'])}</b>")
            for pl in db.get_plans(p["id"]):
                c = db.stock_count(p["id"], pl["plan_name"])
                icon = "🟢" if c > 5 else ("🟡" if c > 0 else "🔴")
                lines.append(f"  {icon} <b>{esc(pl['plan_name'])}</b> — {c} keys")
            lines.append("")
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        lines.append("🟢 Plenty  🟡 Low  🔴 Out of stock")
        await query.edit_message_text("\n".join(lines), reply_markup=admin_keyboard(), parse_mode="HTML")
        return

    # ── Admin: Set Prices ──────────────────────────────────────────────
    if data == "adm:prices" and is_admin(uid):
        await query.edit_message_text("Select product to edit prices:", reply_markup=product_select_keyboard("admprice"))
        return

    if data.startswith("admprice:") and is_admin(uid):
        _, pid = data.split(":", 1)
        st.clear(); st.update({"action": "choose_price_plan", "product_id": pid})
        await query.edit_message_text("Select plan to edit:", reply_markup=plan_select_keyboard(pid, "admplanprice"))
        return

    if data.startswith("admplanprice:") and is_admin(uid):
        _, pid, plan_name = data.split(":", 2)
        st.clear(); st.update({"action": "set_price_value", "product_id": pid, "plan_name": plan_name})
        await query.edit_message_text(f"Send new price for <b>{esc(plan_name)}</b> (numbers only):", parse_mode="HTML")
        return

    # ── Admin: Set Template ────────────────────────────────────────────
    if data == "adm:template" and is_admin(uid):
        await query.edit_message_text("Select product to set delivery template:", reply_markup=product_select_keyboard("admtemplate"))
        return

    if data.startswith("admtemplate:") and is_admin(uid):
        _, pid = data.split(":", 1)
        st.clear(); st.update({"action": "set_template", "product_id": pid})
        await query.edit_message_text(
            "Send the delivery template text.\n\n"
            "Sent to customer after approval along with their key.\n"
            "Use <code>{key}</code> as a placeholder for the key value.",
            parse_mode="HTML",
        )
        return

    # ── Admin: Set APK Link ────────────────────────────────────────────
    if data == "adm:apk" and is_admin(uid):
        await query.edit_message_text("Select product to set APK/download link:", reply_markup=product_select_keyboard("admapk"))
        return

    if data.startswith("admapk:") and is_admin(uid):
        _, pid = data.split(":", 1)
        st.clear(); st.update({"action": "set_apk", "product_id": pid})
        await query.edit_message_text("Send the APK download link or text.")
        return

    # ── Admin: Add Single Key ──────────────────────────────────────────
    if data == "adm:addkey" and is_admin(uid):
        await query.edit_message_text("Select product to add a key:", reply_markup=product_select_keyboard("admsingle"))
        return

    if data.startswith("admsingle:") and is_admin(uid):
        _, pid = data.split(":", 1)
        st.clear(); st.update({"action": "pick_single_plan", "product_id": pid})
        await query.edit_message_text("Select plan:", reply_markup=plan_select_keyboard(pid, "admsingleplan"))
        return

    if data.startswith("admsingleplan:") and is_admin(uid):
        _, pid, plan_name = data.split(":", 2)
        st.clear(); st.update({"action": "add_single_key", "product_id": pid, "plan_name": plan_name})
        await query.edit_message_text(f"Send the key for <b>{esc(plan_name)}</b>:", parse_mode="HTML")
        return

    # ── Admin: Add Bulk Keys ───────────────────────────────────────────
    if data == "adm:bulkkeys" and is_admin(uid):
        await query.edit_message_text("Select product for bulk key upload:", reply_markup=product_select_keyboard("admbulk"))
        return

    if data.startswith("admbulk:") and is_admin(uid):
        _, pid = data.split(":", 1)
        st.clear(); st.update({"action": "pick_bulk_plan", "product_id": pid})
        await query.edit_message_text("Select plan:", reply_markup=plan_select_keyboard(pid, "admbulkplan"))
        return

    if data.startswith("admbulkplan:") and is_admin(uid):
        _, pid, plan_name = data.split(":", 2)
        st.clear(); st.update({"action": "add_bulk_keys", "product_id": pid, "plan_name": plan_name})
        await query.edit_message_text(
            f"Send multiple keys for <b>{esc(plan_name)}</b>, one per line.\nBlank lines are ignored.",
            parse_mode="HTML",
        )
        return

    # ── Admin: Set UPI ─────────────────────────────────────────────────
    if data == "adm:upi" and is_admin(uid):
        st.clear(); st.update({"action": "set_upi"})
        current = db.get_setting("UPI_ID", UPI_ID)
        await query.edit_message_text(
            f"Current UPI: <code>{esc(current)}</code>\n\nSend new UPI ID:", parse_mode="HTML"
        )
        return

    # ── Admin: Set QR ──────────────────────────────────────────────────
    if data == "adm:qr" and is_admin(uid):
        st.clear(); st.update({"action": "set_qr"})
        await query.edit_message_text(
            "Send the QR code image as a photo, or send a file_id/URL as text."
        )
        return

    # ── Admin: Rename Product ──────────────────────────────────────────
    if data == "adm:rename" and is_admin(uid):
        await query.edit_message_text("Select product to rename:", reply_markup=product_select_keyboard("admrename"))
        return

    if data.startswith("admrename:") and is_admin(uid):
        _, pid = data.split(":", 1)
        p = db.get_product(pid)
        if not p:
            await query.edit_message_text("Product not found.", reply_markup=admin_keyboard())
            return
        st.clear(); st.update({"action": "set_label", "product_id": pid})
        await query.edit_message_text(
            f"Current name: <b>{esc(p['label'])}</b>\n\nSend the new product name:",
            parse_mode="HTML",
        )
        return

    # ── Admin: Add New Product ─────────────────────────────────────────
    if data == "adm:addproduct" and is_admin(uid):
        st.clear(); st.update({"action": "add_product_name"})
        await query.edit_message_text(
            "🆕 <b>Add New Product</b>\n\n"
            "Step 1/2 — Send the <b>product display name</b>:\n"
            "<i>(e.g. VIP Loader, Ultra Key, etc.)</i>",
            parse_mode="HTML",
        )
        return

    # ── Add-product plan loop callbacks ───────────────────────────────
    if data.startswith("addpl:more:") and is_admin(uid):
        _, _, pid = data.split(":", 2)
        p = db.get_product(pid)
        st.clear(); st.update({"action": "add_new_plan_name", "product_id": pid})
        plans = db.get_plans(pid)
        plan_lines = "\n".join(f"  • {pl['plan_name']} — ₹{pl['price']}" for pl in plans) or "  (none yet)"
        await query.edit_message_text(
            f"➕ <b>Add Plan for {esc(p['label'] if p else pid)}</b>\n\n"
            f"Current plans:\n{plan_lines}\n\n"
            "Send the <b>plan duration name</b> (e.g. <code>1Day</code>, <code>Week</code>, <code>Month</code>):",
            parse_mode="HTML",
        )
        return

    if data.startswith("addpl:done:") and is_admin(uid):
        _, _, pid = data.split(":", 2)
        p = db.get_product(pid)
        plans = db.get_plans(pid)
        plan_lines = "\n".join(f"  • {pl['plan_name']} — ₹{pl['price']}" for pl in plans) or "  (none)"
        clear_state(uid)
        await query.edit_message_text(
            f"✅ <b>Product created!</b>\n\n"
            f"🎮 <b>{esc(p['label'] if p else pid)}</b>\n\n"
            f"Plans added:\n{plan_lines}\n\n"
            "<i>Use Add Keys to stock this product.</i>",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    # ── Admin: Delete Product ──────────────────────────────────────────
    if data == "adm:delproduct" and is_admin(uid):
        await query.edit_message_text("Select product to delete:", reply_markup=product_select_keyboard("admdelconfirm"))
        return

    if data.startswith("admdelconfirm:") and is_admin(uid):
        _, pid = data.split(":", 1)
        p = db.get_product(pid)
        if not p:
            await query.edit_message_text("Product not found.", reply_markup=admin_keyboard())
            return
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑 Yes, Delete", callback_data=f"admdeldo:{pid}"),
             InlineKeyboardButton("❌ Cancel",       callback_data="admin")],
        ])
        await query.edit_message_text(
            f"⚠️ Are you sure you want to delete <b>{esc(p['label'])}</b>?\n\n"
            "This will remove the product, all its plans and keys permanently.",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    if data.startswith("admdeldo:") and is_admin(uid):
        _, pid = data.split(":", 1)
        p = db.get_product(pid)
        label = p["label"] if p else pid
        db.delete_product(pid)
        await query.edit_message_text(
            f"🗑 <b>{esc(label)}</b> has been deleted.",
            reply_markup=admin_keyboard(),
            parse_mode="HTML",
        )
        return

    # ── Admin: Manage Plans (full CRUD) ───────────────────────────────
    if data == "adm:plans" and is_admin(uid):
        await query.edit_message_text("📐 Select product to manage plans:", reply_markup=product_select_keyboard("admplans"))
        return

    if data.startswith("admplans:") and is_admin(uid):
        _, pid = data.split(":", 1)
        p = db.get_product(pid)
        if not p:
            await query.edit_message_text("Product not found.", reply_markup=admin_keyboard())
            return
        plans = db.get_plans(pid)
        plan_summary = "\n".join(f"  • {pl['plan_name']} — ₹{pl['price']}" for pl in plans) or "  (no plans yet)"
        await query.edit_message_text(
            f"📐 <b>Manage Plans: {esc(p['label'])}</b>\n\n"
            f"{plan_summary}\n\n"
            "<i>Tap an action button below each plan.</i>",
            reply_markup=plan_manager_keyboard(pid),
            parse_mode="HTML",
        )
        return

    if data.startswith("admplinfo:") and is_admin(uid):
        await query.answer("Use the buttons below to edit or delete this plan.", show_alert=False)
        return

    if data.startswith("admplprice:") and is_admin(uid):
        _, pid, plan_name = data.split(":", 2)
        st.clear(); st.update({"action": "edit_plan_price", "product_id": pid, "plan_name": plan_name})
        await query.edit_message_text(
            f"💰 Send new price for plan <b>{esc(plan_name)}</b> (numbers only):",
            parse_mode="HTML",
        )
        return

    if data.startswith("admplname:") and is_admin(uid):
        _, pid, plan_name = data.split(":", 2)
        st.clear(); st.update({"action": "rename_plan_name", "product_id": pid, "plan_name": plan_name})
        await query.edit_message_text(
            f"✏️ Send new duration name for <b>{esc(plan_name)}</b>\n"
            "<i>(e.g. 6hr, 1Day, Week, Month, 60Days)</i>",
            parse_mode="HTML",
        )
        return

    if data.startswith("admpldelask:") and is_admin(uid):
        _, pid, plan_name = data.split(":", 2)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑 Yes, Delete Plan", callback_data=f"admpldel:{pid}:{plan_name}"),
             InlineKeyboardButton("❌ Cancel",            callback_data=f"admplans:{pid}")],
        ])
        await query.edit_message_text(
            f"⚠️ Delete plan <b>{esc(plan_name)}</b>?\n\n"
            "<i>All unsold keys for this plan will also be removed.</i>",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    if data.startswith("admpldel:") and is_admin(uid):
        _, pid, plan_name = data.split(":", 2)
        db.delete_plan(pid, plan_name)
        p = db.get_product(pid)
        plans = db.get_plans(pid)
        plan_summary = "\n".join(f"  • {pl['plan_name']} — ₹{pl['price']}" for pl in plans) or "  (no plans yet)"
        await query.edit_message_text(
            f"🗑 Plan <b>{esc(plan_name)}</b> deleted.\n\n"
            f"📐 <b>{esc(p['label'] if p else pid)}</b> remaining plans:\n{plan_summary}",
            reply_markup=plan_manager_keyboard(pid),
            parse_mode="HTML",
        )
        return

    if data.startswith("admplnew:") and is_admin(uid):
        _, pid = data.split(":", 1)
        p = db.get_product(pid)
        st.clear(); st.update({"action": "add_new_plan_name", "product_id": pid})
        await query.edit_message_text(
            f"➕ <b>New Plan for {esc(p['label'] if p else pid)}</b>\n\n"
            "Send the <b>plan duration name</b>:\n"
            "<i>(e.g. <code>6hr</code>, <code>1Day</code>, <code>Week</code>, <code>Month</code>)</i>",
            parse_mode="HTML",
        )
        return

    # ── Admin: Broadcast ───────────────────────────────────────────────
    if data == "adm:broadcast" and is_admin(uid):
        users = db.get_all_users()
        st.clear(); st.update({"action": "broadcast_msg"})
        await query.edit_message_text(
            f"📢 <b>Broadcast Message</b>\n\n"
            f"Total users: <b>{len(users)}</b>\n\n"
            "Send the message you want to broadcast to all users.\n"
            "<i>HTML formatting is supported.</i>",
            parse_mode="HTML",
        )
        return

    # ── Admin: Pending Orders ──────────────────────────────────────────
    if data == "adm:pending" and is_admin(uid):
        await show_next_pending(query, context)
        return

    # ── Order Approval ─────────────────────────────────────────────────
    if data.startswith("ord:approve:") and is_admin(uid):
        order_id = int(data.split(":")[-1])
        order = db.get_order(order_id)
        if not order or order["status"] != "WAITING":
            await query.edit_message_text("Order not found or already processed.", reply_markup=admin_keyboard())
            return

        key = db.take_key(order["product_id"], order["plan_name"])
        if not key:
            await query.edit_message_text(
                f"❌ No stock for <b>{esc(order['product_id'])}</b> / <b>{esc(order['plan_name'])}</b>!\nAdd keys first.",
                reply_markup=pending_order_keyboard(order_id),
                parse_mode="HTML",
            )
            return

        db.set_order_status(order_id, "APPROVED", key)
        p = db.get_product(order["product_id"])
        product_label = p["label"] if p else order["product_id"]
        template = p["template"] if p else ""
        apk_link = p["apk_link"] if p else ""

        # Build delivery message for customer
        delivery = (
            f"╔═══════════════════╗\n"
            f"  🎉  <b>ORDER APPROVED!</b>  🎉\n"
            f"╚═══════════════════╝\n\n"
            f"🎮 <b>{esc(product_label)}</b>\n"
            f"⏱ Plan: <b>{esc(order['plan_name'])}</b>\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🔑 <b>YOUR KEY:</b>\n"
            f"<code>{esc(key)}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━"
        )
        if template:
            delivery += f"\n\n📋 <b>Instructions:</b>\n<i>{esc(template.replace('{key}', key))}</i>"
        if apk_link:
            delivery += f"\n\n📲 <b>Download / APK:</b>\n{esc(apk_link)}"
        delivery += (
            "\n\n🌟 <b>Thank you for your purchase!</b>\n"
            "💫 <i>Enjoy your product! Come back for more.</i>"
        )

        try:
            # 🎊 animated celebration emoji — plays full animation in Telegram
            await context.bot.send_message(chat_id=order["user_id"], text="🎊")
            await asyncio.sleep(0.5)
            await context.bot.send_message(
                chat_id=order["user_id"], text=delivery, parse_mode="HTML",
                reply_markup=menu_button(),
            )
        except Exception as e:
            log.warning(f"Could not deliver key to user {order['user_id']}: {e}")

        # Delete the screenshot/order message and show clean result
        await safe_delete(context, query.message.chat_id, query.message.message_id)

        remaining = len(db.get_pending_orders())
        await context.bot.send_message(
            chat_id=uid,
            text=(
                f"╔═══════════════════╗\n"
                f"  ✅  <b>APPROVED!</b>\n"
                f"╚═══════════════════╝\n\n"
                f"🆔 Order <b>#{esc(order_id)}</b>\n"
                f"🔑 Key delivered to user!\n\n"
                f"📋 <b>{remaining}</b> order(s) still pending."
            ),
            parse_mode="HTML",
            reply_markup=after_action_keyboard(),
        )
        return

    # ── Order Rejection ────────────────────────────────────────────────
    if data.startswith("ord:reject:") and is_admin(uid):
        order_id = int(data.split(":")[-1])
        order = db.get_order(order_id)
        if not order or order["status"] != "WAITING":
            await query.edit_message_text("Order not found or already processed.", reply_markup=admin_keyboard())
            return

        db.set_order_status(order_id, "REJECTED")
        p_rej = db.get_product(order["product_id"])
        label_rej = p_rej["label"] if p_rej else order["product_id"]

        try:
            # ❌ animated emoji plays in Telegram
            await context.bot.send_message(chat_id=order["user_id"], text="❌")
            await asyncio.sleep(0.5)
            await context.bot.send_message(
                chat_id=order["user_id"],
                text=(
                    f"╔═══════════════════╗\n"
                    f"  ❌  <b>ORDER REJECTED</b>  ❌\n"
                    f"╚═══════════════════╝\n\n"
                    f"🆔 Order ID: <b>#{esc(order_id)}</b>\n"
                    f"🎮 Product: {esc(label_rej)}\n"
                    f"⏱ Plan: {esc(order['plan_name'])}\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"⚠️ <i>Your order has been rejected.</i>\n"
                    f"📩 <i>Contact the owner if this is a mistake.</i>\n"
                    f"━━━━━━━━━━━━━━━━━━━━"
                ),
                parse_mode="HTML",
                reply_markup=menu_button(),
            )
        except Exception as e:
            log.warning(f"Could not notify user {order['user_id']}: {e}")

        # Delete the screenshot/order message and show clean result
        await safe_delete(context, query.message.chat_id, query.message.message_id)

        remaining = len(db.get_pending_orders())
        await context.bot.send_message(
            chat_id=uid,
            text=(
                f"🗑 <b>Order #{esc(order_id)} rejected.</b>\n"
                f"👤 User has been notified.\n\n"
                f"📋 <b>{remaining}</b> order(s) still pending."
            ),
            parse_mode="HTML",
            reply_markup=after_action_keyboard(),
        )
        return


async def show_next_pending(query, context: ContextTypes.DEFAULT_TYPE) -> None:
    pending = db.get_pending_orders()
    if not pending:
        await query.edit_message_text(
            "╔═══════════════════╗\n"
            "  📋  <b>PENDING ORDERS</b>\n"
            "╚═══════════════════╝\n\n"
            "✅ <b>All clear!</b> No pending orders.\n"
            "🎉 <i>You're all caught up!</i>",
            reply_markup=admin_keyboard(),
            parse_mode="HTML",
        )
        return

    row = pending[0]
    remaining = len(pending)
    p = db.get_product(row["product_id"])
    label = p["label"] if p else row["product_id"]
    uname = f"@{esc(row['username'])}" if row["username"] else "—"

    text = (
        f"╔═══════════════════╗\n"
        f"  🆕  <b>NEW ORDER #{esc(row['id'])}</b>  🆕\n"
        f"╚═══════════════════╝\n\n"
        f"👤 <b>User:</b> {esc(row['user_id'])}  {uname}\n"
        f"🎮 <b>Product:</b> {esc(label)}\n"
        f"⏱ <b>Plan:</b> {esc(row['plan_name'])}\n"
        f"💰 <b>Amount:</b> {esc(money(row['price']))}\n"
        f"🕐 <b>Time:</b> {time.strftime('%d %b %Y, %I:%M %p', time.localtime(row['created_at']))}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📋 <i>{remaining} order(s) pending in total</i>"
    )

    kb = pending_order_keyboard(row["id"])

    if row["screenshot_file_id"]:
        try:
            # Send screenshot as new message with approve/reject buttons
            await query.edit_message_text("⬇️ See order below:", reply_markup=None)
            await context.bot.send_photo(
                chat_id=query.message.chat_id,
                photo=row["screenshot_file_id"],
                caption=text,
                reply_markup=kb,
                parse_mode="HTML",
            )
            return
        except Exception as e:
            log.warning(f"Could not send screenshot: {e}")

    # Fallback or no screenshot
    await query.edit_message_text(
        text + ("\n\n<i>(No screenshot attached)</i>" if not row["screenshot_file_id"] else ""),
        reply_markup=kb,
        parse_mode="HTML",
    )


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    uid = update.effective_user.id
    chat_id = update.effective_chat.id
    st = get_state(uid)
    action = st.get("action")

    db.add_user(uid, update.effective_user.username or "")

    # ── Customer: Payment screenshot ───────────────────────────────────
    if action == "waiting_payment_screenshot":
        pid = st.get("product_id")
        plan_name = st.get("plan_name")
        price = st.get("price")
        screenshot_file_id = None

        if update.message.photo:
            screenshot_file_id = update.message.photo[-1].file_id
        elif update.message.document:
            screenshot_file_id = update.message.document.file_id

        if not screenshot_file_id:
            await update.message.reply_text(
                "📸 Please send your payment screenshot as a <b>photo</b>.",
                parse_mode="HTML",
            )
            return

        username = update.effective_user.username or ""
        order_id = db.create_order(uid, username, pid, plan_name, price, screenshot_file_id)

        # Delete the payment page message for a clean chat
        pay_msg_id = st.get("payment_msg_id")
        clear_state(uid)
        if pay_msg_id:
            await safe_delete(context, chat_id, pay_msg_id)

        # Delete the customer's screenshot to reduce clutter
        try:
            await update.message.delete()
        except Exception:
            pass

        # Animated "waiting" emoji — Telegram plays a full animation for single emoji
        try:
            anim = await context.bot.send_message(chat_id=chat_id, text="⏳")
            await asyncio.sleep(1.5)
            await safe_delete(context, chat_id, anim.message_id)
        except Exception:
            pass

        receipt = await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"╔═══════════════════╗\n"
                f"  📬  <b>ORDER RECEIVED!</b>\n"
                f"╚═══════════════════╝\n\n"
                f"🆔 Order ID: <b>#{esc(order_id)}</b>\n\n"
                f"✅ <i>Screenshot submitted successfully!</i>\n"
                f"👨‍💼 <i>Owner will verify and approve shortly.</i>\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🔔 <b>Status:</b> ⏳ <i>Waiting for approval</i>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"💡 <i>You'll receive your key here once approved!</i>"
            ),
            parse_mode="HTML",
            reply_markup=menu_button(),
        )
        get_state(uid)["menu_msg_id"] = receipt.message_id

        # Notify admin
        p = db.get_product(pid)
        label = p["label"] if p else pid
        uname_display = f"@{esc(username)}" if username else "-"
        admin_caption = (
            f"╔═══════════════════╗\n"
            f"  🔔  <b>NEW ORDER!</b>  🔔\n"
            f"╚═══════════════════╝\n\n"
            f"🆔 <b>Order #{esc(order_id)}</b>\n\n"
            f"👤 <b>User:</b> {esc(uid)}  {uname_display}\n"
            f"🎮 <b>Product:</b> {esc(label)}\n"
            f"⏱ <b>Plan:</b> {esc(plan_name)}\n"
            f"💰 <b>Amount:</b> {esc(money(price))}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👇 <i>Approve or Reject below</i>"
        )
        try:
            await context.bot.send_photo(
                chat_id=ADMIN_ID,
                photo=screenshot_file_id,
                caption=admin_caption,
                reply_markup=pending_order_keyboard(order_id),
                parse_mode="HTML",
            )
        except Exception as e:
            log.warning(f"Photo notify failed: {e}. Sending text fallback.")
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=admin_caption,
                    reply_markup=pending_order_keyboard(order_id),
                    parse_mode="HTML",
                )
            except Exception as e2:
                log.error(f"Admin notify failed: {e2}")
        return

    # ── Admin text responses ────────────────────────────────────────────
    if not is_admin(uid):
        if not action:
            await send_home(update, context)
        return

    if action == "set_price_value":
        pid = st["product_id"]
        plan_name = st["plan_name"]
        try:
            new_price = int(update.message.text.strip())
        except (ValueError, AttributeError):
            await update.message.reply_text("Please send a valid number.")
            return
        db.set_plan_price(pid, plan_name, new_price)
        clear_state(uid)
        await update.message.reply_text(
            f"✅ Price for <b>{esc(plan_name)}</b> updated to <b>{esc(money(new_price))}</b>.",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    if action == "set_template":
        pid = st["product_id"]
        template = update.message.text or ""
        db.set_template(pid, template)
        clear_state(uid)
        p = db.get_product(pid)
        await update.message.reply_text(
            f"✅ Template for <b>{esc(p['label'] if p else pid)}</b> updated.",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    if action == "set_apk":
        pid = st["product_id"]
        apk_link = update.message.text or ""
        db.set_apk_link(pid, apk_link)
        clear_state(uid)
        p = db.get_product(pid)
        await update.message.reply_text(
            f"✅ APK/link for <b>{esc(p['label'] if p else pid)}</b> updated.",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    if action == "add_single_key":
        pid = st["product_id"]
        plan_name = st["plan_name"]
        key_value = (update.message.text or "").strip()
        if not key_value:
            await update.message.reply_text("Key cannot be empty.")
            return
        db.add_keys(pid, plan_name, [key_value])
        clear_state(uid)
        total = db.stock_count(pid, plan_name)
        await update.message.reply_text(
            f"✅ Key added for <b>{esc(plan_name)}</b>.\nTotal stock: <b>{total}</b>",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    if action == "add_bulk_keys":
        pid = st["product_id"]
        plan_name = st["plan_name"]
        text = update.message.text or ""
        keys = [line.strip() for line in text.splitlines() if line.strip()]
        if not keys:
            await update.message.reply_text("No keys found. Send one key per line.")
            return
        count = db.add_keys(pid, plan_name, keys)
        clear_state(uid)
        total = db.stock_count(pid, plan_name)
        await update.message.reply_text(
            f"✅ Added <b>{count}</b> keys for <b>{esc(plan_name)}</b>.\nTotal stock: <b>{total}</b>",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    if action == "set_upi":
        upi = (update.message.text or "").strip()
        if not upi:
            await update.message.reply_text("UPI ID cannot be empty.")
            return
        db.set_setting("UPI_ID", upi)
        clear_state(uid)
        await update.message.reply_text(
            f"✅ UPI ID updated to <code>{esc(upi)}</code>.",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    if action == "set_qr":
        qr_value = ""
        if update.message.photo:
            qr_value = update.message.photo[-1].file_id
        elif update.message.document:
            qr_value = update.message.document.file_id
        elif update.message.text:
            qr_value = update.message.text.strip()
        if not qr_value:
            await update.message.reply_text("Please send a photo or a file_id/URL text.")
            return
        db.set_setting("QR_PHOTO", qr_value)
        clear_state(uid)
        await update.message.reply_text("✅ QR photo updated.", reply_markup=admin_keyboard())
        return

    if action == "set_label":
        pid = st["product_id"]
        new_label = (update.message.text or "").strip()
        if not new_label:
            await update.message.reply_text("Name cannot be empty.")
            return
        db.rename_product(pid, new_label)
        clear_state(uid)
        await update.message.reply_text(
            f"✅ Product renamed to <b>{esc(new_label)}</b>.",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    if action == "add_product_name":
        label = (update.message.text or "").strip()
        if not label:
            await update.message.reply_text("Product name cannot be empty. Send again:")
            return
        pid = label.upper().replace(" ", "_")
        suffix = 0
        base_pid = pid
        while db.get_product(pid):
            suffix += 1
            pid = f"{base_pid}_{suffix}"
        ok = db.add_product(pid, label)
        if not ok:
            await update.message.reply_text("❌ Failed to create product. Try a different name.")
            return
        st.clear(); st.update({"action": "add_new_plan_name", "product_id": pid, "from_new_product": True})
        await update.message.reply_text(
            f"✅ Product <b>{esc(label)}</b> created!\n\n"
            "Now let's add plans.\n\n"
            "Step 2 — Send the <b>plan duration name</b>:\n"
            "<i>(e.g. <code>6hr</code>, <code>1Day</code>, <code>Week</code>, <code>Month</code>)</i>",
            parse_mode="HTML",
        )
        return

    if action == "add_new_plan_name":
        plan_name = (update.message.text or "").strip()
        if not plan_name:
            await update.message.reply_text("Plan name cannot be empty. Send again:")
            return
        st.update({"action": "add_new_plan_price", "plan_name": plan_name})
        await update.message.reply_text(
            f"💰 Send the <b>price</b> for plan <b>{esc(plan_name)}</b> (numbers only, e.g. <code>50</code>):",
            parse_mode="HTML",
        )
        return

    if action == "add_new_plan_price":
        pid = st["product_id"]
        plan_name = st["plan_name"]
        from_new = st.get("from_new_product", False)
        try:
            price = int((update.message.text or "").strip())
            if price <= 0:
                raise ValueError
        except (ValueError, AttributeError):
            await update.message.reply_text("Please send a valid positive number for price.")
            return
        db.set_plan_price(pid, plan_name, price)
        plans = db.get_plans(pid)
        plan_lines = "\n".join(f"  ✅ {pl['plan_name']} — ₹{pl['price']}" for pl in plans)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Add Another Plan", callback_data=f"addpl:more:{pid}"),
             InlineKeyboardButton("✅ Done",             callback_data=f"addpl:done:{pid}")],
        ])
        p = db.get_product(pid)
        st.clear(); st.update({"action": None})
        await update.message.reply_text(
            f"✅ Plan <b>{esc(plan_name)}</b> — ₹{price} added!\n\n"
            f"📦 <b>{esc(p['label'] if p else pid)}</b> plans so far:\n{plan_lines}\n\n"
            "Add another plan or tap Done:",
            parse_mode="HTML",
            reply_markup=kb,
        )
        return

    if action == "edit_plan_price":
        pid = st["product_id"]
        plan_name = st["plan_name"]
        try:
            new_price = int((update.message.text or "").strip())
            if new_price <= 0:
                raise ValueError
        except (ValueError, AttributeError):
            await update.message.reply_text("Please send a valid positive number.")
            return
        db.set_plan_price(pid, plan_name, new_price)
        clear_state(uid)
        p = db.get_product(pid)
        await update.message.reply_text(
            f"✅ Price updated: <b>{esc(plan_name)}</b> → ₹{new_price}",
            parse_mode="HTML",
            reply_markup=plan_manager_keyboard(pid),
        )
        return

    if action == "rename_plan_name":
        pid = st["product_id"]
        old_name = st["plan_name"]
        new_name = (update.message.text or "").strip()
        if not new_name:
            await update.message.reply_text("Plan name cannot be empty. Send again:")
            return
        ok = db.rename_plan(pid, old_name, new_name)
        clear_state(uid)
        if ok:
            await update.message.reply_text(
                f"✅ Plan renamed: <b>{esc(old_name)}</b> → <b>{esc(new_name)}</b>",
                parse_mode="HTML",
                reply_markup=plan_manager_keyboard(pid),
            )
        else:
            await update.message.reply_text(
                f"❌ Rename failed (name may already exist).",
                reply_markup=plan_manager_keyboard(pid),
            )
        return

    if action == "broadcast_msg":
        msg_text = update.message.text or ""
        if not msg_text.strip():
            await update.message.reply_text("Message cannot be empty. Send again:")
            return
        clear_state(uid)
        users = db.get_all_users()
        sent = 0
        failed = 0
        for row in users:
            try:
                await context.bot.send_message(
                    chat_id=row["user_id"],
                    text=msg_text,
                    parse_mode="HTML",
                )
                sent += 1
            except Exception:
                failed += 1
        await update.message.reply_text(
            f"📢 <b>Broadcast complete!</b>\n\n"
            f"✅ Delivered: <b>{sent}</b>\n"
            f"❌ Failed: <b>{failed}</b>",
            parse_mode="HTML",
            reply_markup=admin_keyboard(),
        )
        return

    # Fallback
    await send_home(update, context)


# ----------------------------- MAIN -----------------------------------

async def post_init(application) -> None:
    """Set bot commands shown in the Telegram menu button."""
    await application.bot.set_my_commands([
        BotCommand("start",   "🏠 Main Menu"),
        BotCommand("menu",    "🛍 Shop Menu"),
        BotCommand("history", "🧾 My Orders"),
    ])


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    from telegram.error import Conflict, NetworkError, TimedOut
    err = context.error
    if isinstance(err, Conflict):
        log.warning("Conflict: another bot instance running. Waiting 10s...")
        await asyncio.sleep(10)
    elif isinstance(err, (NetworkError, TimedOut)):
        log.warning(f"Network issue: {err}")
    else:
        log.error(f"Unhandled error: {err}", exc_info=err)


def main() -> None:
    log.info("Starting Key Shop Bot...")
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start",   start))
    app.add_handler(CommandHandler("menu",    menu_command))
    app.add_handler(CommandHandler("history", history_command))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_message))
    app.add_error_handler(error_handler)

    log.info("Polling mode...")
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
