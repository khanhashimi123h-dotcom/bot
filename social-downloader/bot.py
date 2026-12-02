import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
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
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
CHANNELS_FILE = DATA_DIR / "channels.json"
GROUP_SEED_MARKER = DATA_DIR / ".default_groups_seeded"
ALLOWED_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("khan-social-downloader")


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
    """Seed configured groups once, then let the owner manage the saved list."""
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


def home_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 راهنمای دانلود", callback_data="help")],
        [InlineKeyboardButton("👥 عضویت در گروه‌ها", callback_data="join"), InlineKeyboardButton("✅ بررسی عضویت", callback_data="check")],
        [InlineKeyboardButton("🛠 پنل مدیر", callback_data="admin")],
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


def join_keyboard(rows):
    buttons = []
    for idx, row in enumerate(rows, 1):
        buttons.append([InlineKeyboardButton(f"👥 عضویت در گروه {idx}", url=row["invite_url"])])
    buttons.append([InlineKeyboardButton("✅ من عضو شدم؛ بررسی کن", callback_data="check")])
    return InlineKeyboardMarkup(buttons)


async def send_home(update, context):
    target = update.effective_message
    if not target:
        return
    await target.reply_text(
        "سلام رفیق! 👋\n\nلینک عمومی Instagram یا TikTok را بفرست تا بررسی کنم.\n"
        "📹 ریلز و ویدیوهای عمومی؛ بعضی استوری‌های عمومی در صورت فعال بودن لینک\n"
        "🖼 عکس پروفایل/صفحهٔ کامل همیشه قابل دریافت نیست.\n\n"
        "🔒 فقط لینک محتوای عمومی را بفرست؛ لینک خصوصی، حساب کاربری یا کوکی قبول نمی‌شود.",
        reply_markup=home_keyboard(),
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    missing = await membership_ok(user_id, context)
    if missing:
        await update.effective_message.reply_text("برای استفاده، اول در گروه‌های زیر عضو شو:", reply_markup=join_keyboard(missing))
        return
    await send_home(update, context)


async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "help":
        await query.edit_message_text("لینک عمومی پست، ریلز یا ویدیوی TikTok را همین‌جا بفرست.\n\nحداکثر اندازهٔ فایل: %s MB. لینک‌های خصوصی و پروفایل‌های کامل پشتیبانی نمی‌شوند." % MAX_MB, reply_markup=home_keyboard())
    elif query.data in ("join", "check"):
        missing = await membership_ok(query.from_user.id, context)
        if missing:
            await query.edit_message_text("هنوز عضویت در همهٔ گروه‌ها تأیید نشده. بعد از عضویت دکمهٔ بررسی را بزن:", reply_markup=join_keyboard(missing))
        else:
            await query.edit_message_text("✅ عضویت تأیید شد. حالا لینک عمومی را بفرست.", reply_markup=home_keyboard())
    elif query.data == "admin":
        if query.from_user.id != OWNER_ID:
            await query.answer("این پنل فقط برای مدیر اصلی است.", show_alert=True)
            return
        await query.edit_message_text(
            "🛠 پنل مدیر\n\nدستورهای مدیریت عضویت اجباری گروه‌ها:\n"
            "/group_add CHAT_ID LINK\n/group_list\n/group_remove CHAT_ID\n\n"
            "ربات را در هر گروه مدیر کن تا بتواند عضویت را بررسی کند. دستورهای قدیمی channel_add/list/remove هم فعال‌اند.",
            reply_markup=home_keyboard(),
        )


async def channel_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("روش استفاده:\n/group_add -1001234567890 https://t.me/yourgroup")
        return
    chat_id, invite_url = context.args[0], context.args[1]
    if not re.fullmatch(r"-?\d+|@[A-Za-z0-9_]{5,}", chat_id) or not invite_url.startswith("https://t.me/"):
        await update.effective_message.reply_text("شناسهٔ گروه یا لینک دعوت درست نیست.")
        return
    rows = channels_load()
    rows = [r for r in rows if str(r.get("chat_id")) != chat_id]
    rows.append({"chat_id": chat_id, "invite_url": invite_url})
    channels_save(rows)
    await update.effective_message.reply_text("✅ گروه ذخیره شد. مطمئن شو ربات در آن گروه مدیر است.")


async def channel_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    rows = channels_load()
    text = "\n".join(f"• {r['chat_id']} — {r['invite_url']}" for r in rows) or "هیچ گروهی ثبت نشده."
    await update.effective_message.reply_text("👥 گروه‌های اجباری:\n" + text)


async def channel_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("روش استفاده: /group_remove CHAT_ID")
        return
    key = context.args[0]
    rows = channels_load()
    filtered = [r for r in rows if str(r.get("chat_id")) != key]
    channels_save(filtered)
    await update.effective_message.reply_text("✅ حذف شد." if len(filtered) != len(rows) else "این شناسه پیدا نشد.")


def download_sync(url, folder):
    output = str(Path(folder) / "%(title).60B-%(id)s.%(ext)s")
    cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "--no-part", "--max-filesize", f"{MAX_MB}M", "-f", "best[ext=mp4]/best", "-o", output, url]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "دانلود انجام نشد")[-900:])
    files = [p for p in Path(folder).iterdir() if p.is_file()]
    if not files:
        raise RuntimeError("فایلی از لینک دریافت نشد؛ شاید محتوا خصوصی، حذف‌شده یا فعلاً پشتیبانی‌نشده باشد.")
    file_path = max(files, key=lambda p: p.stat().st_size)
    if file_path.stat().st_size > MAX_MB * 1024 * 1024:
        raise RuntimeError(f"فایل از سقف {MAX_MB} MB بزرگ‌تر است.")
    return file_path


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    missing = await membership_ok(user_id, context)
    if missing:
        await update.effective_message.reply_text("برای دانلود، اول عضو گروه‌ها شو:", reply_markup=join_keyboard(missing))
        return
    raw = (update.effective_message.text or "").strip()
    match = re.search(r"https?://\S+", raw)
    url = match.group(0).rstrip(".,!?،؟") if match else ""
    if not valid_url(url):
        await update.effective_message.reply_text("لطفاً یک لینک https عمومی از Instagram یا TikTok بفرست.")
        return
    status = await update.effective_message.reply_text("⏳ لینک بررسی می‌شود…")
    try:
        async with DOWNLOAD_SEMAPHORE:
            await status.edit_text("📥 در حال دریافت. لطفاً کمی صبر کن…")
            with tempfile.TemporaryDirectory(prefix="khan_dl_") as folder:
                file_path = await asyncio.to_thread(download_sync, url, folder)
                caption = "✅ آماده شد؛ فقط برای استفاده‌ای که اجازه‌اش را داری."
                with file_path.open("rb") as media:
                    if file_path.suffix.lower() in (".mp4", ".mov", ".m4v"):
                        await update.effective_message.reply_video(video=media, caption=caption, supports_streaming=True)
                    else:
                        await update.effective_message.reply_document(document=media, caption=caption)
        await status.delete()
    except subprocess.TimeoutExpired:
        await status.edit_text("⌛ دریافت بیشتر از زمان مجاز طول کشید. لطفاً بعداً دوباره تلاش کن.")
    except Exception as exc:
        log.info("Download failed: %s", exc)
        await status.edit_text("❌ این لینک الان قابل دریافت نیست. ممکن است خصوصی، منقضی، بزرگ‌تر از سقف یا موقتاً پشتیبانی‌نشده باشد.")


async def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seed_default_groups()
    if shutil.which("yt-dlp") is None:
        raise SystemExit("yt-dlp is missing; install dependencies from requirements.txt")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("channel_add", channel_add))
    app.add_handler(CommandHandler("channel_list", channel_list))
    app.add_handler(CommandHandler("channel_remove", channel_remove))
    app.add_handler(CommandHandler("group_add", channel_add))
    app.add_handler(CommandHandler("group_list", channel_list))
    app.add_handler(CommandHandler("group_remove", channel_remove))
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
