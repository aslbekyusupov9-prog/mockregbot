"""O'rin band qilish boti.
pip install "python-telegram-bot[job-queue]>=21"
python bot.py
"""
import asyncio, csv, io, json, os, re, sqlite3
from datetime import datetime, time, timedelta, timezone
from telegram import (InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, KeyboardButton,
                      ReplyKeyboardMarkup, ReplyKeyboardRemove, Update)
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

BOT_TOKEN = os.environ.get("BOT_TOKEN", "8970147460:AAFhoBxnImzdqbjOg4SDGPWabUM3Y")
ADMIN_PHONES = {"998200015888", "998995062142", "998936970923"}
ROOMS = 10  # maksimal xona soni
SEATS = 15  # bir xonadagi o'rinlar soni

db = sqlite3.connect("orinlar.db")
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, passport TEXT, phone TEXT,
  answers TEXT DEFAULT '[]', step INTEGER DEFAULT 0, status TEXT DEFAULT 'form', room INTEGER, seat INTEGER,
  UNIQUE(room, seat));
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY, phone TEXT);
CREATE TABLE IF NOT EXISTS questions(id INTEGER PRIMARY KEY, text TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
""")
# eski bazaga chek ustunlarini qo'shish
for col in ("receipt", "receipt_type", "consent_at"):
    if col not in [r["name"] for r in db.execute("PRAGMA table_info(users)")]:
        db.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
db.executescript("""
CREATE TABLE IF NOT EXISTS receipts(uid TEXT PRIMARY KEY, user_id INTEGER);
CREATE TABLE IF NOT EXISTS log(ts TEXT, admin_id INTEGER, action TEXT);
""")
TZ = timezone(timedelta(hours=5))  # Toshkent

def now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")

def audit(admin_id, action):
    run("INSERT INTO log VALUES(?,?,?)", now(), admin_id, action)

def passport_taken(passport, uid):
    return run("SELECT 1 FROM users WHERE passport=? AND id!=? AND status IN ('review','unpaid','pending','approved')",
               passport, uid).fetchone()

async def ask_consent(bot, uid):
    await send(bot, uid, "Ro'yxatdan o'tish uchun ism, passport, telefon va to'lov chekingiz saqlanadi "
               "hamda faqat joy band qilish uchun ishlatiladi. Rozimisiz?",
               reply_markup=Kb([[Btn("✅ Roziman", callback_data="agree")]]))

async def review(bot, uid):
    await send(bot, uid, "Tekshiring:\n\n" + card(user(uid)), reply_markup=Kb(
        [[Btn("✅ To'g'ri", callback_data="sure"), Btn("✏️ Qaytadan", callback_data="redo")]]))

def run(sql, *a):
    with db:
        return db.execute(sql, a)

def user(uid):
    return run("SELECT * FROM users WHERE id=?", uid).fetchone()

def is_admin(uid):
    r = run("SELECT phone FROM admins WHERE id=?", uid).fetchone()
    return bool(r) and r["phone"] in ADMIN_PHONES

def payment_text():
    r = run("SELECT value FROM settings WHERE key='pay'").fetchone()
    return r["value"] if r else None

def contact_kb():
    return ReplyKeyboardMarkup([[KeyboardButton("📱 Raqamni yuborish", request_contact=True)]],
                               resize_keyboard=True, one_time_keyboard=True)

def panel():
    items = [("⏳ So'rovlar", "pending"), ("🪑 Joylar", "seats"), ("📣 Xabar yuborish", "cast"),
             ("❓ Savollar", "questions"), ("💳 To'lov xabari", "pay"), ("📄 Ro'yxat (Excel)", "export")]
    return Kb([[Btn(t, callback_data=d) for t, d in items[i:i+2]] for i in range(0, 6, 2)])

async def send(bot, uid, text, **kw):
    try:
        await bot.send_message(uid, text, **kw)
        return True
    except TelegramError:
        return False

async def safe_edit(q, text=None, **kw):
    try:
        if text is None:
            await q.edit_message_reply_markup(**kw)
        else:
            await q.edit_message_text(text, **kw)
    except TelegramError:
        pass

async def ask_payment(bot, uid):
    text = payment_text()
    if not text:
        return await send(bot, uid, "To'lov ma'lumoti hali kiritilmagan. Birozdan keyin /start bosing.")
    await send(bot, uid, text + "\n\n📎 Chek rasmini shu yerga yuboring, keyin «To'ladim» tugmasini bosing.",
               reply_markup=Kb([[Btn("✅ To'ladim", callback_data="paid")]]))

async def next_question(bot, uid):
    step = user(uid)["step"]
    base = ["Ism va familiyangizni yozing:", "Passport seriya va raqamingiz (masalan AA1234567):",
            "Telefon raqamingizni yuboring:"]
    extra = [r["text"] for r in run("SELECT text FROM questions ORDER BY id")]
    qs = base + extra
    if step >= len(qs):
        run("UPDATE users SET status='review' WHERE id=?", uid)
        await send(bot, uid, "Ma'lumotlar qabul qilindi.", reply_markup=ReplyKeyboardRemove())
        return await review(bot, uid)
    await send(bot, uid, qs[step], reply_markup=contact_kb() if step == 2 else ReplyKeyboardRemove())

async def start(update, context):
    uid = update.effective_user.id
    context.user_data.clear()
    u = user(uid)
    if u and u["status"] == "approved":
        return await update.message.reply_text(f"Sizning joyingiz: {u['room']}-xona, {u['seat']}-stol.")
    if u and u["status"] == "pending":
        return await update.message.reply_text("So'rovingiz tekshirilmoqda.")
    if u and u["status"] == "unpaid":
        return await ask_payment(context.bot, uid)
    if u and u["status"] == "review":
        return await review(context.bot, uid)
    await ask_consent(context.bot, uid)

async def admin(update, context):
    context.user_data.clear()
    if is_admin(update.effective_user.id):
        return await update.message.reply_text("Admin panel:", reply_markup=panel())
    context.user_data["mode"] = "login"
    await update.message.reply_text("Tasdiqlash uchun raqamingizni tugma orqali yuboring:",
                                    reply_markup=contact_kb())

async def message(update, context):
    msg, uid = update.message, update.effective_user.id
    mode = context.user_data.get("mode")
    if mode == "login":
        c = msg.contact
        # faqat o'z raqami qabul qilinadi, birovning kontakti emas
        phone = "".join(filter(str.isdigit, c.phone_number)) if c and c.user_id == uid else ""
        context.user_data.clear()
        if phone not in ADMIN_PHONES:
            return await msg.reply_text("Ruxsat yo'q.", reply_markup=ReplyKeyboardRemove())
        run("INSERT OR REPLACE INTO admins VALUES(?,?)", uid, phone)
        await msg.reply_text("✅ Tasdiqlandi.", reply_markup=ReplyKeyboardRemove())
        return await msg.reply_text("Admin panel:", reply_markup=panel())
    if mode and is_admin(uid):
        context.user_data.clear()
        if mode == "cast":
            ok = 0
            for r in run("SELECT id FROM users").fetchall():
                try:
                    await msg.copy(r["id"])
                    ok += 1
                except TelegramError:
                    pass
                await asyncio.sleep(0.05)
            return await msg.reply_text(f"{ok} ta mijozga yuborildi.", reply_markup=panel())
        if not msg.text:
            return await msg.reply_text("Faqat matn yuboring.", reply_markup=panel())
        if mode == "question":
            run("INSERT INTO questions(text) VALUES(?)", msg.text)
        else:
            run("INSERT OR REPLACE INTO settings VALUES('pay',?)", msg.text)
        return await msg.reply_text("Saqlandi.", reply_markup=panel())

    u = user(uid)
    if u and u["status"] == "unpaid":
        if msg.photo:
            file, kind = msg.photo[-1], "photo"
        elif msg.document:
            file, kind = msg.document, "document"
        else:
            return await msg.reply_text("Iltimos, chek rasmini yoki PDF faylini yuboring.")
        old = run("SELECT user_id FROM receipts WHERE uid=?", file.file_unique_id).fetchone()
        if old and old["user_id"] != uid:
            return await msg.reply_text("Bu chek avval ishlatilgan. O'zingizning chekingizni yuboring.")
        run("INSERT OR REPLACE INTO receipts VALUES(?,?)", file.file_unique_id, uid)
        run("UPDATE users SET receipt=?, receipt_type=? WHERE id=?", file.file_id, kind, uid)
        return await msg.reply_text("Chek qabul qilindi. Endi tugmani bosing:",
                                    reply_markup=Kb([[Btn("✅ To'ladim", callback_data="paid")]]))
    if not u or u["status"] != "form":
        return await msg.reply_text("Boshlash uchun /start bosing.")
    step = u["step"]
    value = msg.contact.phone_number if step == 2 and msg.contact else msg.text
    if not value:
        return await msg.reply_text("Iltimos, matn yuboring.")
    if step == 1:
        value = value.replace(" ", "").upper()
        if not re.fullmatch(r"[A-Z]{2}[0-9]{7}", value):
            return await msg.reply_text("Format noto'g'ri. Masalan: AA1234567")
        if passport_taken(value, uid):
            return await msg.reply_text("Bu passport allaqachon ro'yxatda. Admin bilan bog'laning.")
    if step == 2 and not 9 <= len(re.sub(r"\D", "", value)) <= 15:
        return await msg.reply_text("Telefon raqami noto'g'ri.")
    if step < 3:
        column = ("name", "passport", "phone")[step]
        run(f"UPDATE users SET {column}=? WHERE id=?", value.strip(), uid)
    else:
        q = run("SELECT text FROM questions ORDER BY id LIMIT 1 OFFSET ?", step - 3).fetchone()
        answers = json.loads(u["answers"]) + [[q["text"] if q else "?", value]]
        run("UPDATE users SET answers=? WHERE id=?", json.dumps(answers, ensure_ascii=False), uid)
    run("UPDATE users SET step=step+1 WHERE id=?", uid)
    await next_question(context.bot, uid)

def card(u):
    extra = "".join(f"\n{q}: {a}" for q, a in json.loads(u["answers"]))
    return f"👤 {u['name']}\n🪪 {u['passport']}\n📱 {u['phone']}{extra}"[:4000]

def review_kb(uid):
    return Kb([[Btn("✅ Tasdiqlash", callback_data=f"ok|{uid}"), Btn("❌ Rad etish", callback_data=f"no|{uid}")]])

async def send_request(bot, admin_id, u):
    if u["receipt"]:
        method = bot.send_photo if u["receipt_type"] == "photo" else bot.send_document
        try:
            await method(admin_id, u["receipt"], caption=f"Chek: {u['name']}"[:1000])
        except TelegramError:
            pass
    await send(bot, admin_id, "💰 To'lov so'rovi\n" + card(u), reply_markup=review_kb(u["id"]))

def free_seat():
    taken = {(r["room"], r["seat"]) for r in run("SELECT room,seat FROM users WHERE room IS NOT NULL")}
    for room in range(1, ROOMS + 1):
        for seat in range(1, SEATS + 1):
            if (room, seat) not in taken:
                return room, seat
    return None, None

async def button(update, context):
    q, uid, bot = update.callback_query, update.effective_user.id, context.bot
    await q.answer()
    action, _, arg = q.data.partition("|")
    if action in ("agree", "redo"):
        u = user(uid)
        if u and u["status"] not in (("form", "cancelled") if action == "agree" else ("review",)):
            return
        run("INSERT OR REPLACE INTO users(id, consent_at) VALUES(?,?)", uid, now())
        return await next_question(bot, uid)
    if action == "sure":
        u = user(uid)
        if not u or u["status"] != "review":
            return
        if passport_taken(u["passport"], uid):
            return await send(bot, uid, "Bu passport allaqachon ro'yxatda. Admin bilan bog'laning.")
        run("UPDATE users SET status='unpaid' WHERE id=?", uid)
        return await ask_payment(bot, uid)
    if action == "paid":
        u = user(uid)
        if u and u["status"] == "unpaid" and not u["receipt"]:
            return await send(bot, uid, "Avval chek rasmini yuboring.")
        if not run("UPDATE users SET status='pending' WHERE id=? AND status='unpaid'", uid).rowcount:
            return
        await safe_edit(q, reply_markup=None)
        await send(bot, uid, "So'rovingiz adminga yuborildi. Tasdiqlanishini kuting.")
        for a in run("SELECT id FROM admins").fetchall():
            if is_admin(a["id"]):
                await send_request(bot, a["id"], user(uid))
        return
    if not is_admin(uid):
        return
    context.user_data.clear()
    if action in ("ok", "no"):
        u = user(int(arg))
        if not u or u["status"] != "pending":
            return await safe_edit(q, "Bu so'rov allaqachon ko'rib chiqilgan.")
        if action == "ok":
            room, seat = free_seat()
            if room is None:
                return await send(bot, uid, "❌ Bo'sh joy qolmadi! (Barcha xonalar to'lgan)")
            run("UPDATE users SET status='approved', room=?, seat=? WHERE id=?", room, seat, u["id"])
            audit(uid, f"tasdiqladi: {u['name']} -> {room}/{seat}")
            await send(bot, u["id"], f"✅ To'lov tasdiqlandi!\nJoyingiz: {room}-xona, {seat}-stol.")
            return await safe_edit(q, f"✅ {u['name']}: {room}-xona, {seat}-stol")
        run("UPDATE users SET status='unpaid', receipt=NULL WHERE id=?", u["id"])
        audit(uid, f"rad etdi: {u['name']}")
        await send(bot, u["id"], "❌ To'lov tasdiqlanmadi. Tekshirib, qayta urinib ko'ring.")
        await ask_payment(bot, u["id"])
        return await safe_edit(q, f"❌ Rad etildi: {u['name']}")
    if action == "pending":
        rows = run("SELECT * FROM users WHERE status='pending' LIMIT 10").fetchall()
        for u in rows:
            await send_request(bot, uid, u)
        if not rows:
            await send(bot, uid, "Yangi so'rov yo'q.")
    elif action == "seats":
        rows = run("SELECT * FROM users WHERE status='approved' ORDER BY room,seat").fetchall()
        text = f"Band: {len(rows)}\nBo'shatish: /boshat xona stol\nKo'chirish: /kochir xona stol yangi_xona yangi_stol\nTarix: /tarix\n" + "\n".join(f"{r['room']}-xona {r['seat']}-stol: {r['name']}" for r in rows)
        for i in range(0, len(text), 4000):
            await send(bot, uid, text[i:i+4000])
    elif action in ("cast", "pay", "addq"):
        context.user_data["mode"] = "question" if action == "addq" else action
        prompt = {"cast": "Mijozlarga yuboriladigan xabarni yozing (rasm ham mumkin). Bekor qilish: /admin",
                  "pay": f"Hozirgi: {payment_text() or 'yo`q'}\n\nKarta raqami va summa bilan yangi matn yozing:",
                  "addq": "Yangi savol matnini yozing:"}[action]
        await send(bot, uid, prompt)
    elif action in ("questions", "delq"):
        if action == "delq":
            run("DELETE FROM questions WHERE id=?", int(arg))
        keys = [[Btn("🗑 " + r["text"][:40], callback_data=f"delq|{r['id']}")]
                for r in run("SELECT * FROM questions ORDER BY id")]
        keys.append([Btn("➕ Savol qo'shish", callback_data="addq")])
        await send(bot, uid, "Qo'shimcha savollar (o'chirish uchun ustiga bosing):", reply_markup=Kb(keys))
    elif action == "export":
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Ism", "Passport", "Telefon", "Holat", "Xona", "Stol", "Javoblar"])
        safe = lambda v: "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v
        for r in run("SELECT * FROM users ORDER BY room,seat"):
            try:
                ans = "; ".join(f"{k}: {v}" for k, v in json.loads(r["answers"] or "[]"))
            except (TypeError, ValueError):
                ans = r["answers"] or ""
            row = [r[k] for k in ("name", "passport", "phone", "status", "room", "seat")] + [ans]
            w.writerow([safe(v) for v in row])
        await bot.send_document(uid, out.getvalue().encode("utf-8-sig"), filename="mijozlar.csv")

async def seat_command(update, context):
    msg, uid = update.message, update.effective_user.id
    if not is_admin(uid):
        return
    cmd = msg.text.split()[0][1:].split("@")[0]
    if cmd == "tarix":
        rows = run("SELECT * FROM log ORDER BY rowid DESC LIMIT 20").fetchall()
        return await msg.reply_text("\n".join(f"{r['ts']} [{r['admin_id']}] {r['action']}" for r in rows)[:4000] or "Bo'sh.")
    args = context.args
    if len(args) != (2 if cmd == "boshat" else 4) or not all(a.isdigit() for a in args):
        return await msg.reply_text("Masalan: /boshat 1 3 yoki /kochir 1 3 2 5")
    n = [int(a) for a in args]
    u = run("SELECT * FROM users WHERE room=? AND seat=?", n[0], n[1]).fetchone()
    if not u:
        return await msg.reply_text("Bu joy bo'sh.")
    if cmd == "boshat":
        run("UPDATE users SET status='cancelled', room=NULL, seat=NULL, receipt=NULL WHERE id=?", u["id"])
        text = "Joyingiz bekor qilindi. Savol bo'lsa, admin bilan bog'laning."
    else:
        if not 1 <= n[2] <= ROOMS or not 1 <= n[3] <= SEATS:
            return await msg.reply_text(f"Bunday joy yo'q (xona: 1..{ROOMS}, stol: 1..{SEATS}).")
        try:
            run("UPDATE users SET room=?, seat=? WHERE id=?", n[2], n[3], u["id"])
        except sqlite3.IntegrityError:
            return await msg.reply_text("Yangi joy band.")
        text = f"Joyingiz o'zgardi: {n[2]}-xona, {n[3]}-stol."
    audit(uid, f"{cmd} {' '.join(args)}: {u['name']}")
    await send(context.bot, u["id"], text)
    await msg.reply_text("Bajarildi.")

async def backup(context):
    os.makedirs("backups", exist_ok=True)
    target = sqlite3.connect(f"backups/orinlar-{datetime.now(TZ):%a}.db")  # oxirgi 7 kun
    db.backup(target)
    target.close()

def main():
    app = Application.builder().token(BOT_TOKEN).build()
    private = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", start, private))
    app.add_handler(CommandHandler("admin", admin, private))
    app.add_handler(CommandHandler(["boshat", "kochir", "tarix"], seat_command, private))
    app.job_queue.run_daily(backup, time(23, 0, tzinfo=TZ))
    app.job_queue.run_once(backup, 5)
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE & ~filters.COMMAND, message))
    app.run_polling()

if __name__ == "__main__":
    main()
