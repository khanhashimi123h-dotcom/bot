import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
MAX_MB = int(os.getenv("MAX_DOWNLOAD_MB", "45"))
TIMEOUT_SECONDS = int(os.getenv("DOWNLOAD_TIMEOUT_SECONDS", "150"))
MAX_CONCURRENT = max(1, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "1")))
FREE_DOWNLOAD_LIMIT = 5
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
CHANNELS_FILE = DATA_DIR / "channels.json"
GROUP_SEED_MARKER = DATA_DIR / ".default_groups_seeded"
DB_FILE = DATA_DIR / "users.sqlite3"
ALLOWED_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT)
DB_LOCK = threading.Lock()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("khan-social-downloader")

TEXT = {
    "fa": {
        "home": "سلام رفیق! 👋\n\nلینک عمومی Instagram یا TikTok را بفرست.\n📹 پست، ریلز و ویدیوهای عمومی؛ استوری فقط وقتی لینک فعال و عمومی باشد.\n\n{quota}\n🔒 محتوای خصوصی یا لینک نیازمند ورود پشتیبانی نمی‌شود.",
        "quota_free": "🎁 دانلود رایگان: {remaining} از {limit} ویدیو باقی مانده. بعد از آن عضویت در گروه لازم است.",
        "quota_member": "✅ عضویت گروه تأیید است؛ دانلود نامحدود فعال است.",
        "join_gate": "سهمیهٔ رایگان {limit} ویدیو تمام شد. برای ادامه، در گروه زیر عضو شو و دکمهٔ بررسی را بزن:",
        "join_button": "👥 عضویت در گروه {idx}",
        "check_button": "✅ بررسی عضویت",
        "help_button": "📥 راهنمای دانلود",
        "join_menu": "👥 گروه عضویت",
        "admin_button": "🛠 پنل مدیر",
        "lang_fa": "🌐 فارسی",
        "lang_en": "🌐 English",
        "help": "لینک عمومی پست، ریلز یا ویدیوی TikTok را بفرست.\nحداکثر اندازه: {max_mb} MB. لینک خصوصی و دریافت کامل پروفایل پشتیبانی نمی‌شود.",
        "no_groups": "در حال حاضر گروه اجباری ثبت نشده است.",
        "not_joined": "هنوز عضویت همهٔ گروه‌ها تأیید نشده. بعد از عضویت دکمهٔ بررسی را بزن:",
        "joined": "✅ عضویت تأیید شد. حالا لینک عمومی را بفرست.",
        "bad_url": "لطفاً یک لینک https عمومی از Instagram یا TikTok بفرست.",
        "checking": "⏳ لینک بررسی می‌شود…",
        "downloading": "📥 در حال دریافت؛ کمی صبر کن…",
        "success_free": "✅ دانلود شد. {used}/{limit} ویدیوی رایگان استفاده شد؛ {remaining} تا باقی مانده.",
        "success_free_other": "✅ فایل آماده شد. دانلودهای رایگان ویدیویی هنوز استفاده نشده‌اند.",
        "success_member": "✅ ویدیو آماده شد.",
        "timeout": "⌛ دریافت بیش از زمان مجاز طول کشید. بعداً دوباره تلاش کن.",
        "rate_limited": "⏳ Instagram دسترسی ناشناس این سرور را موقتاً محدود کرده است. بعداً دوباره امتحان کن؛ ربات رمز یا کوکی حساب را نمی‌گیرد.",
        "failed": "❌ این لینک فعلاً قابل دریافت نیست؛ شاید خصوصی، منقضی، بزرگ‌تر از سقف یا پشتیبانی‌نشده باشد.",
        "admin": "🛠 پنل مدیر\n\n/group_add CHAT_ID LINK\n/group_list\n/group_remove CHAT_ID\n\nربات باید در هر گروه مدیر باشد. دستورهای قدیمی channel_add/list/remove هم فعال‌اند.",
        "admin_only": "این پنل فقط برای مدیر اصلی است.",
        "add_usage": "روش استفاده:\n/group_add -1001234567890 https://t.me/yourgroup",
        "bad_group": "شناسهٔ گروه یا لینک دعوت درست نیست.",
        "group_saved": "✅ گروه ذخیره شد. مطمئن شو ربات در آن گروه مدیر است.",
        "groups_list": "👥 گروه‌های اجباری:\n{items}",
        "no_groups_saved": "هیچ گروهی ثبت نشده.",
        "remove_usage": "روش استفاده: /group_remove CHAT_ID",
        "removed": "✅ گروه حذف شد.",
        "not_found": "این شناسه پیدا نشد.",
        "language_prompt": "زبان را انتخاب کن / Choose your language:",
        "language_saved": "✅ زبان روی فارسی تنظیم شد.",
        "language_saved_en": "✅ Language set to English.",
    },
    "en": {
        "home": "Hi! 👋\n\nSend a public Instagram or TikTok link.\n📹 Public posts, reels, and videos; stories only while the link is active and public.\n\n{quota}\n🔒 Private or login-required content is not supported.",
        "quota_free": "🎁 Free downloads: {remaining} of {limit} videos left. After that, join the group to continue.",
        "quota_member": "✅ Group membership verified; unlimited downloads are enabled.",
        "join_gate": "Your {limit} free videos are used. Join the group below and tap Check membership to continue:",
        "join_button": "👥 Join group {idx}",
        "check_button": "✅ Check membership",
        "help_button": "📥 Download help",
        "join_menu": "👥 Join group",
        "admin_button": "🛠 Admin panel",
        "lang_fa": "🌐 فارسی",
        "lang_en": "🌐 English",
        "help": "Send a public post, reel, or TikTok video link.\nMaximum file size: {max_mb} MB. Private links and full profile downloads are not supported.",
        "no_groups": "No required group is configured right now.",
        "not_joined": "Membership in all required groups is not confirmed yet. Join, then tap Check:",
        "joined": "✅ Membership confirmed. Send a public link now.",
        "bad_url": "Please send a public https link from Instagram or TikTok.",
        "checking": "⏳ Checking the link…",
        "downloading": "📥 Downloading; please wait…",
        "success_free": "✅ Downloaded. {used}/{limit} free videos used; {remaining} left.",
        "success_free_other": "✅ Your file is ready. Your free video downloads are unchanged.",
        "success_member": "✅ Your video is ready.",
        "timeout": "⌛ The download took too long. Please try again later.",
        "rate_limited": "⏳ Instagram temporarily limited anonymous access from this server. Please try again later; the bot does not use account passwords or cookies.",
        "failed": "❌ This link cannot be downloaded right now. It may be private, expired, too large, or unsupported.",
        "admin": "🛠 Admin panel\n\n/group_add CHAT_ID LINK\n/group_list\n/group_remove CHAT_ID\n\nMake the bot an admin in each group. The old channel_add/list/remove commands still work.",
        "admin_only": "This panel is for the main admin only.",
        "add_usage": "Usage:\n/group_add -1001234567890 https://t.me/yourgroup",
        "bad_group": "The group ID or invite link is invalid.",
        "group_saved": "✅ Group saved. Make sure the bot is an admin there.",
        "groups_list": "👥 Required groups:\n{items}",
        "no_groups_saved": "No groups are saved.",
        "remove_usage": "Usage: /group_remove CHAT_ID",
        "removed": "✅ Group removed.",
        "not_found": "That ID was not found.",
        "language_prompt": "Choose your language / زبان را انتخاب کن:",
        "language_saved": "✅ Language set to Persian.",
        "language_saved_en": "✅ Language set to English.",
    },
}


def tr(lang, key, **values):
    return TEXT[lang].get(key, TEXT["fa"][key]).format(**values)


def db_connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, free_downloads INTEGER NOT NULL DEFAULT 0, language TEXT NOT NULL)")
    return conn


def default_language(telegram_lang):
    code = (telegram_lang or "").lower().replace("_", "-")
    return "en" if code.startswith("en") else "fa"


def get_user_state(user_id, telegram_lang=None):
    with DB_LOCK:
        conn = db_connect()
        try:
            default = default_language(telegram_lang)
            conn.execute("INSERT OR IGNORE INTO users(user_id, free_downloads, language) VALUES (?, 0, ?)", (user_id, default))
            row = conn.execute("SELECT free_downloads, language FROM users WHERE user_id = ?", (user_id,)).fetchone()
            conn.commit()
            return int(row[0]), row[1]
        finally:
            conn.close()


def set_user_language(user_id, language, telegram_lang=None):
    with DB_LOCK:
        conn = db_connect()
        try:
            default = default_language(telegram_lang)
            conn.execute("INSERT OR IGNORE INTO users(user_id, free_downloads, language) VALUES (?, 0, ?)", (user_id, default))
            conn.execute("UPDATE users SET language = ? WHERE user_id = ?", (language, user_id))
            conn.commit()
        finally:
            conn.close()


def add_free_download(user_id, telegram_lang=None):
    with DB_LOCK:
        conn = db_connect()
        try:
            default = default_language(telegram_lang)
            conn.execute("INSERT OR IGNORE INTO users(user_id, free_downloads, language) VALUES (?, 0, ?)", (user_id, default))
            conn.execute("UPDATE users SET free_downloads = free_downloads + 1 WHERE user_id = ?", (user_id,))
            conn.commit()
            row = conn.execute("SELECT free_downloads, language FROM users WHERE user_id = ?", (user_id,)).fetchone()
            return int(row[0]), row[1]
        finally:
            conn.close()


def channels_load():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        rows = json.loads(CHANNELS_FILE.read_text(encoding="utf-8"))
        return rows if isinstance(rows, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def channels_save(rows):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CHANNELS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CHANNELS_FILE)


def seed_default_groups():
    if GROUP_SEED_MARKER.exists():
        return
    try:
        defaults = json.loads(os.getenv("DEFAULT_GROUPS_JSON", "[]"))
    except json.JSONDecodeError:
        log.warning("DEFAULT_GROUPS_JSON is not valid JSON")
        defaults = []
    rows = channels_load()
    existing = {str(row.get("chat_id")) for row in rows}
    if isinstance(defaults, list):
        for row in defaults:
            if isinstance(row, dict) and row.get("chat_id") and row.get("invite_url"):
                if str(row["chat_id"]) not in existing:
                    rows.append({"chat_id": str(row["chat_id"]), "invite_url": row["invite_url"]})
                    existing.add(str(row["chat_id"]))
    channels_save(rows)
    GROUP_SEED_MARKER.touch()


def home_keyboard(lang):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr(lang, "help_button"), callback_data="help")],
        [InlineKeyboardButton(tr(lang, "join_menu"), callback_data="join"), InlineKeyboardButton(tr(lang, "check_button"), callback_data="check")],
        [InlineKeyboardButton(tr(lang, "lang_fa"), callback_data="lang_fa"), InlineKeyboardButton(tr(lang, "lang_en"), callback_data="lang_en")],
        [InlineKeyboardButton(tr(lang, "admin_button"), callback_data="admin")],
    ])


def valid_url(raw):
    try:
        parsed = urlparse(raw.strip())
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (host in ALLOWED_HOSTS or host.endswith(".tiktok.com"))
    except ValueError:
        return False


async def membership_ok(user_id, context):
    missing = []
    for row in channels_load():
        try:
            member = await context.bot.get_chat_member(chat_id=row["chat_id"], user_id=user_id)
            if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
                missing.append(row)
        except Exception as exc:
            log.warning("Membership check failed for %s: %s", row.get("chat_id"), exc)
            missing.append(row)
    return missing


def join_keyboard(rows, lang):
    buttons = [[InlineKeyboardButton(tr(lang, "join_button", idx=idx), url=row["invite_url"])] for idx, row in enumerate(rows, 1)]
    buttons.append([InlineKeyboardButton(tr(lang, "check_button"), callback_data="check")])
    return InlineKeyboardMarkup(buttons)


async def send_join_gate(message, rows, lang):
    if not rows:
        await message.reply_text(tr(lang, "no_groups"), reply_markup=home_keyboard(lang))
    else:
        await message.reply_text(tr(lang, "join_gate", limit=FREE_DOWNLOAD_LIMIT), reply_markup=join_keyboard(rows, lang))


async def send_home(update, context):
    target = update.effective_message
    user = update.effective_user
    if not target or not user:
        return
    used, lang = get_user_state(user.id, user.language_code)
    missing = await membership_ok(user.id, context)
    quota = tr(lang, "quota_free", remaining=max(0, FREE_DOWNLOAD_LIMIT - used), limit=FREE_DOWNLOAD_LIMIT) if missing else tr(lang, "quota_member")
    await target.reply_text(tr(lang, "home", quota=quota), reply_markup=home_keyboard(lang))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_home(update, context)


async def language_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    if context.args and context.args[0].lower() in ("fa", "en"):
        language = context.args[0].lower()
        set_user_language(user.id, language, user.language_code)
        used, lang = get_user_state(user.id, user.language_code)
        missing = await membership_ok(user.id, context)
        quota = tr(lang, "quota_free", remaining=max(0, FREE_DOWNLOAD_LIMIT - used), limit=FREE_DOWNLOAD_LIMIT) if missing else tr(lang, "quota_member")
        await update.effective_message.reply_text(tr(lang, "home", quota=quota), reply_markup=home_keyboard(lang))
        return
    await update.effective_message.reply_text(tr(default_language(user.language_code), "language_prompt"), reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton(TEXT["fa"]["lang_fa"], callback_data="lang_fa"), InlineKeyboardButton(TEXT["en"]["lang_en"], callback_data="lang_en")]
    ]))


async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = query.from_user
    used, lang = get_user_state(user.id, user.language_code)
    data = query.data
    if data in ("lang_fa", "lang_en"):
        lang = data[-2:]
        set_user_language(user.id, lang, user.language_code)
        used, lang = get_user_state(user.id, user.language_code)
        missing = await membership_ok(user.id, context)
        quota = tr(lang, "quota_free", remaining=max(0, FREE_DOWNLOAD_LIMIT - used), limit=FREE_DOWNLOAD_LIMIT) if missing else tr(lang, "quota_member")
        await query.edit_message_text(tr(lang, "home", quota=quota), reply_markup=home_keyboard(lang))
    elif data == "help":
        await query.edit_message_text(tr(lang, "help", max_mb=MAX_MB), reply_markup=home_keyboard(lang))
    elif data in ("join", "check"):
        missing = await membership_ok(user.id, context)
        if missing:
            if used >= FREE_DOWNLOAD_LIMIT:
                await query.edit_message_text(tr(lang, "join_gate", limit=FREE_DOWNLOAD_LIMIT), reply_markup=join_keyboard(missing, lang))
            else:
                quota = tr(lang, "quota_free", remaining=FREE_DOWNLOAD_LIMIT - used, limit=FREE_DOWNLOAD_LIMIT)
                await query.edit_message_text(tr(lang, "home", quota=quota), reply_markup=home_keyboard(lang))
        else:
            await query.edit_message_text(tr(lang, "joined"), reply_markup=home_keyboard(lang))
    elif data == "admin":
        if user.id != OWNER_ID:
            await query.edit_message_text(tr(lang, "admin_only"), reply_markup=home_keyboard(lang))
            return
        await query.edit_message_text(tr(lang, "admin"), reply_markup=home_keyboard(lang))


async def group_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    _, lang = get_user_state(update.effective_user.id, update.effective_user.language_code)
    if len(context.args) < 2:
        await update.effective_message.reply_text(tr(lang, "add_usage"))
        return
    chat_id, invite_url = context.args[0], context.args[1]
    if not re.fullmatch(r"-?\d+|@[A-Za-z0-9_]{5,}", chat_id) or not invite_url.startswith("https://t.me/"):
        await update.effective_message.reply_text(tr(lang, "bad_group"))
        return
    rows = channels_load()
    rows = [r for r in rows if str(r.get("chat_id")) != chat_id]
    rows.append({"chat_id": chat_id, "invite_url": invite_url})
    channels_save(rows)
    await update.effective_message.reply_text(tr(lang, "group_saved"))


async def group_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    _, lang = get_user_state(update.effective_user.id, update.effective_user.language_code)
    rows = channels_load()
    items = "\n".join(f"• {r['chat_id']} — {r['invite_url']}" for r in rows) or tr(lang, "no_groups_saved")
    await update.effective_message.reply_text(tr(lang, "groups_list", items=items))


async def group_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    _, lang = get_user_state(update.effective_user.id, update.effective_user.language_code)
    if not context.args:
        await update.effective_message.reply_text(tr(lang, "remove_usage"))
        return
    key = context.args[0]
    rows = channels_load()
    filtered = [r for r in rows if str(r.get("chat_id")) != key]
    channels_save(filtered)
    await update.effective_message.reply_text(tr(lang, "removed") if len(filtered) != len(rows) else tr(lang, "not_found"))


def download_sync(url, folder):
    output = str(Path(folder) / "%(title).60B-%(id)s.%(ext)s")
    cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--no-part", "--max-filesize", f"{MAX_MB}M", "-f", "best[ext=mp4]/best", "-o", output, url]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "download failed")[-900:])
    files = [p for p in Path(folder).iterdir() if p.is_file()]
    if not files:
        raise RuntimeError("No media file was returned")
    file_path = max(files, key=lambda p: p.stat().st_size)
    if file_path.stat().st_size > MAX_MB * 1024 * 1024:
        raise RuntimeError("File exceeds the configured size limit")
    return file_path


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    used, lang = get_user_state(user.id, user.language_code)
    missing = await membership_ok(user.id, context)
    if missing and used >= FREE_DOWNLOAD_LIMIT:
        await send_join_gate(message, missing, lang)
        return
    raw = (message.text or "").strip()
    match = re.search(r"https?://\S+", raw)
    url = match.group(0).rstrip(".,!?،؟") if match else ""
    if not valid_url(url):
        await message.reply_text(tr(lang, "bad_url"))
        return
    status = await message.reply_text(tr(lang, "checking"))
    try:
        async with DOWNLOAD_SEMAPHORE:
            missing = await membership_ok(user.id, context)
            used, lang = get_user_state(user.id, user.language_code)
            if missing and used >= FREE_DOWNLOAD_LIMIT:
                await status.delete()
                await send_join_gate(message, missing, lang)
                return
            await status.edit_text(tr(lang, "downloading"))
            with tempfile.TemporaryDirectory(prefix="khan_dl_") as folder:
                file_path = await asyncio.to_thread(download_sync, url, folder)
                is_video = file_path.suffix.lower() in (".mp4", ".mov", ".m4v")
                caption = "✅ آماده شد؛ فقط برای استفاده‌ای که اجازه‌اش را داری." if lang == "fa" else "✅ Ready; use only content you have permission to download."
                with file_path.open("rb") as media:
                    if is_video:
                        await message.reply_video(video=media, caption=caption, supports_streaming=True)
                    else:
                        await message.reply_document(document=media, caption=caption)
            if missing and is_video:
                used, lang = add_free_download(user.id, user.language_code)
                remaining = max(0, FREE_DOWNLOAD_LIMIT - used)
                await status.edit_text(tr(lang, "success_free", used=used, limit=FREE_DOWNLOAD_LIMIT, remaining=remaining))
                if used >= FREE_DOWNLOAD_LIMIT:
                    current_missing = await membership_ok(user.id, context)
                    if current_missing:
                        await message.reply_text(tr(lang, "join_gate", limit=FREE_DOWNLOAD_LIMIT), reply_markup=join_keyboard(current_missing, lang))
            else:
                await status.edit_text(tr(lang, "success_member") if not missing else tr(lang, "success_free_other"))
    except subprocess.TimeoutExpired:
        await status.edit_text(tr(lang, "timeout"))
    except Exception as exc:
        log.info("Download failed: %s", exc)
        details = str(exc).lower()
        if "instagram.com" in url.lower() and ("rate-limit" in details or "redirected to the login page" in details):
            error_key = "rate_limited"
        else:
            error_key = "failed"
        await status.edit_text(tr(lang, error_key))


async def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seed_default_groups()
    with DB_LOCK:
        conn = db_connect()
        conn.close()
    if shutil.which("yt-dlp") is None:
        raise SystemExit("yt-dlp is missing; install dependencies from requirements.txt")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("lang", language_command))
    app.add_handler(CommandHandler("group_add", group_add))
    app.add_handler(CommandHandler("group_list", group_list))
    app.add_handler(CommandHandler("group_remove", group_remove))
    app.add_handler(CommandHandler("channel_add", group_add))
    app.add_handler(CommandHandler("channel_list", group_list))
    app.add_handler(CommandHandler("channel_remove", group_remove))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    log.info("Bot is starting; concurrent downloads=%s", MAX_CONCURRENT)
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)
    try:
        await asyncio.Event().wait()
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
