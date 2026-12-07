"""Each user can choose their own exact name for addressing this bot."""
import re
import sqlite3
import time
from pathlib import Path
from modules.runtime_paths import runtime_db_file
from modules.group_id import normalize_group_id

DATABASE = runtime_db_file('personal_bot_names.sqlite3')
_WAITING = {}
_TTL = 600
_CONNECTION = None
_OPENED_PATH = None


def _db():
    global _CONNECTION, _OPENED_PATH
    path = str(DATABASE)
    if _CONNECTION is None or _OPENED_PATH != path:
        if _CONNECTION is not None:
            _CONNECTION.close()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        _CONNECTION = sqlite3.connect(path)
        _CONNECTION.execute('CREATE TABLE IF NOT EXISTS names (user_id TEXT PRIMARY KEY, name TEXT NOT NULL)')
        _CONNECTION.commit()
        _OPENED_PATH = path
    return _CONNECTION


def _key(chat_id, user_id):
    return normalize_group_id(chat_id), str(user_id)


def _clean(text):
    return ' '.join(str(text or '').split())


def _valid(name):
    return bool(name and len(name) <= 40 and '\n' not in name and '\r' not in name
                and all(ch.isprintable() for ch in name)
                and name not in {'تغییر نام', 'انصراف', 'لغو', 'نام پیش فرض', 'نام پیش‌فرض'})


def get(user_id):
    if not user_id: return None
    row = _db().execute('SELECT name FROM names WHERE user_id=?', (str(user_id),)).fetchone()
    return row[0] if row else None


def set_name(user_id, name):
    name = _clean(name)
    if not user_id or not _valid(name): return False
    db = _db()
    with db:
        db.execute('INSERT INTO names(user_id,name) VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name',(str(user_id),name))
    return True


def reset(user_id):
    db = _db()
    with db: db.execute('DELETE FROM names WHERE user_id=?',(str(user_id),))


def waiting(chat_id, user_id):
    key = _key(chat_id,user_id)
    started = _WAITING.get(key)
    if started is None: return False
    if time.monotonic() - started > _TTL:
        _WAITING.pop(key,None)
        return False
    return True


def begin(chat_id,user_id):
    now = time.monotonic()
    for key, started in list(_WAITING.items()):
        if now - started > _TTL: _WAITING.pop(key,None)
    while len(_WAITING) >= 2000: _WAITING.pop(next(iter(_WAITING)))
    _WAITING[_key(chat_id,user_id)] = now


def matches(user_id,text):
    name = get(user_id)
    value = _clean(text).casefold()
    if name is None: return value in ('ربات','روباه')
    return value == name.casefold()


def interested(chat_id, user_id, text):
    if not user_id or not str(text or '').strip(): return False
    value = _clean(text)
    return (waiting(chat_id,user_id) or value in ('تغییر نام','نام پیش فرض','نام پیش‌فرض')
            or value.startswith('تغییر نام ') or value.casefold() in ('ربات','روباه')
            or matches(user_id,value))


async def handle(event,chat_id,user_id,text):
    if not user_id: return False
    raw = str(text or '').strip()
    value = _clean(raw)
    key = _key(chat_id,user_id)
    if value in ('نام پیش فرض','نام پیش‌فرض'):
        reset(user_id); _WAITING.pop(key,None)
        await event.reply('✅ نام پیش‌فرض بازگشت؛ برای صدا زدن از «ربات» یا «روباه» استفاده کنید.')
        return True
    if value == 'تغییر نام':
        begin(chat_id,user_id)
        await event.reply('🦊 اسم جدیدی که می‌خواهید با آن صدایم کنید را بفرستید. برای لغو بنویسید «انصراف».')
        return True
    if value.startswith('تغییر نام '):
        name = value[len('تغییر نام '):].strip()
        if not set_name(user_id,name):
            await event.reply('❌ نام معتبر نیست؛ نامی بین ۱ تا ۴۰ نویسه بفرستید.')
        else:
            _WAITING.pop(key,None)
            await event.reply(f'✅ از این پس برای صدا زدن من بنویسید «{name}».')
        return True
    if waiting(chat_id,user_id):
        if value in ('انصراف','لغو'):
            _WAITING.pop(key,None); await event.reply('تغییر نام لغو شد.'); return True
        if not set_name(user_id,raw):
            await event.reply('❌ نام معتبر نیست؛ نامی بین ۱ تا ۴۰ نویسه بفرستید یا انصراف را بنویسید.')
            return True
        _WAITING.pop(key,None)
        await event.reply(f'✅ از این پس برای صدا زدن من بنویسید «{_clean(raw)}».')
        return True
    if matches(user_id,raw):
        name=get(user_id) or 'روباه'
        await event.reply(f'🦊 سلام، من {name} هستم 🤖\n\nبرای آشنایی با امکانات و خدمات بیشتر، کلمه «راهنما» را ارسال کنید.')
        return True
    if get(user_id) and value.casefold() in ('ربات','روباه'):
        return True  # Suppress the old wake words only for this user.
    return False
