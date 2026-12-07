"""Personal wake names, retired words, and moderation protection regressions."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from handlers import message_handler as handler
from modules import personal_bot_name as names
from modules import native_admin_warning_lock as warning_lock
from modules import native_admin_exemption as exemption
from modules import gif_spam_detector as gifs
from modules import light_spam_ingest as light
from modules import config_manager
from modules.group_id import normalize_group_id
from modules.spam_detector import SpamDetector
from test_bio_link_guard import FakeEvent
from test_native_admin_warning_period import _setup_scenario, _user


@pytest.fixture
def name_db(tmp_path, monkeypatch):
    monkeypatch.setattr(names, 'DATABASE', tmp_path/'names.sqlite3')
    names._WAITING.clear()
    yield
    names._WAITING.clear()
    if names._CONNECTION is not None:
        names._CONNECTION.close()
        names._CONNECTION = None
        names._OPENED_PATH = None


class ReplyEvent:
    def __init__(self): self.replies=[]
    async def reply(self,text): self.replies.append(text)


def test_personal_names_are_isolated_persistent_and_resettable(name_db):
    async def run():
        a,b=ReplyEvent(),ReplyEvent()
        assert await names.handle(a,-1,1,'ربات')
        assert 'روباه' in a.replies[-1]
        assert await names.handle(a,-1,1,'تغییر نام')
        assert not await names.handle(b,-1,2,'خروس')
        assert await names.handle(a,-1,1,'خروس')
        assert names.get(1)=='خروس' and names.get(2) is None
        names._CONNECTION.close(); names._CONNECTION=None
        assert names.get(1)=='خروس'
        before=len(a.replies)
        assert await names.handle(a,-2,1,'روباه') and len(a.replies)==before
        assert await names.handle(a,-2,1,'ربات') and len(a.replies)==before
        assert await names.handle(a,-2,1,'خروس') and 'من خروس هستم' in a.replies[-1]
        assert await names.handle(b,-1,2,'روباه') and 'من روباه هستم' in b.replies[-1]
        assert await names.handle(a,-2,1,'نام پیش فرض')
        assert await names.handle(a,-2,1,'ربات') and 'من روباه هستم' in a.replies[-1]
    asyncio.run(run())


def test_name_validation_cancel_and_scope(name_db):
    async def run():
        a=ReplyEvent()
        assert await names.handle(a,1,5,'تغییر نام')
        assert not names.waiting(2,5)
        assert await names.handle(a,1,5,'انصراف')
        assert names.get(5) is None
        assert await names.handle(a,1,5,'تغییر نام '+('الف'*41))
        assert names.get(5) is None
        assert await names.handle(a,1,5,'تغییر نام Fox')
        assert names.matches(5,'fox') and not names.matches(5,'Fox plus')
    asyncio.run(run())


def test_actual_group_handler_changes_name_per_user(tmp_path, monkeypatch, name_db):
    chat=-1_000_000_922_101
    bot, deleted, tracker, actions=_setup_scenario(tmp_path,monkeypatch,chat)
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    a,b=_user(222001),_user(222002)
    async def send(user,text,mid):
        event=FakeEvent(chat,user,text,mid)
        await handler.handle_new_message(bot,event)
        return event
    async def run():
        assert 'اسم جدید' in (await send(a,'تغییر نام',1001)).replies[-1][0]
        assert 'خروس' in (await send(a,'خروس',1002)).replies[-1][0]
        assert 'من خروس هستم' in (await send(a,'خروس',1003)).replies[-1][0]
        assert not (await send(a,'ربات',1004)).replies
        assert not (await send(a,'روباه',1005)).replies
        assert 'من روباه هستم' in (await send(b,'روباه',1006)).replies[-1][0]
    asyncio.run(run())


def test_native_admin_gif_burst_exempt_cold_cache_and_other_user_not_exempt(tmp_path, monkeypatch, name_db):
    chat=-1_000_000_922_102
    bot, deleted, tracker, actions=_setup_scenario(tmp_path,monkeypatch,chat)
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    gifs.reset_all()
    async def run():
        for uid in (440044,223344):
            for n in range(7):
                event=FakeEvent(chat,_user(uid),'',2000+uid+n)
                event.message.document=SimpleNamespace(mime_type='image/gif',attributes=[])
                event.message.gif=True
                await handler.handle_new_message(bot,event)
                await asyncio.sleep(0)
        assert not any(mid in ids for _,ids in deleted for mid in range(442044,442051))
        assert tracker.get_count(chat,440044)==0
        assert (chat,440044) not in gifs.GIF_COUNTER
        assert not gifs.is_flagged(chat,440044)
        assert gifs.is_flagged(chat,223344)
    try: asyncio.run(run())
    finally: gifs.reset_all()


def test_failed_role_lookup_is_not_a_negative_role_or_punishment(tmp_path, monkeypatch, name_db):
    chat=-1_000_000_922_103
    bot,deleted,tracker,actions=_setup_scenario(tmp_path,monkeypatch,chat)
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    async def failed(*args): raise RuntimeError('network failure')
    bot.client.get_permissions=failed
    async def run():
        for n in range(3):
            event=FakeEvent(chat,_user(440044),f'تخلف {n}',3000+n)
            await handler.handle_new_message(bot,event)
        assert not deleted and not actions.warnings and not actions.bans and not actions.mutes
        assert exemption._cached_role(bot,chat,440044) is None
    asyncio.run(run())


def test_light_spam_detection_defers_punishment_for_role_check(monkeypatch):
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    bot=SimpleNamespace(_big_spam_incidents={},native_group_admin_cache={},_light_admin_bypass=lambda *_:False)
    event=SimpleNamespace(chat_id=-103,sender_id=9001,is_private=False,message=SimpleNamespace(id=1,message='بیوچک🥺'*30,caption=None))
    result=light.ingest_event(bot,event)
    assert result.detected and not result.skip_heavy
    assert bot._big_spam_incidents=={}


def test_old_warning_lock_is_cleared_without_admin_cache(monkeypatch):
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    bot=SimpleNamespace(message_delete_queue=SimpleNamespace(enqueue=lambda *_a,**_kw:pytest.fail('must not delete')))
    warning_lock.begin(bot,-123,7,trigger_message_id=100)
    event=SimpleNamespace(chat_id=-123,sender_id=7,is_private=False,message=SimpleNamespace(id=101))
    assert not warning_lock.drop_if_active(bot,event)
    assert not warning_lock.is_active(bot,-123,7)


def test_words_retired_in_repository_and_in_existing_runtime(tmp_path,monkeypatch):
    repo=Path(__file__).resolve().parents[1]
    base=repo/'config'/'banned_words.txt'; retired=repo/'config'/'banned_words_retired.txt'
    listed={x.strip() for x in base.read_text().splitlines() if x.strip() and not x.startswith('#')}
    retired_words={x.strip() for x in retired.read_text().splitlines() if x.strip() and not x.startswith('#')}
    assert not {'بی','کیرم','کیر'} & listed
    assert {'بی','کیرم','کیر'} <= retired_words
    assert {'بی ام','کیرتو میخام','بی‌غیرت'} <= listed
    (tmp_path/'banned_words.txt').write_text('بی\nکیرم\nکیر\nتست\n')
    conf=tmp_path/'config.json';conf.write_text('{"check_banned_words": true, "banned_words": ["بی", "کیرم", "کیر"]}')
    monkeypatch.setattr(config_manager,'runtime_config_file',lambda name:tmp_path/name)
    cm=config_manager.ConfigManager(config_path=str(conf))
    assert not {'بی','کیرم','کیر'} & cm.banned_words
    assert not {'بی','کیرم','کیر'} & set((tmp_path/'banned_words.txt').read_text().splitlines())
    detector=SpamDetector(cm)
    for word in ('بی','کیرم','کیر'):
        assert not detector.check_banned_words(word)[0],word


def test_ad_guard_checks_admin_even_for_strong_ad_identity(monkeypatch):
    from modules.ad_spam_guard import detector
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    monkeypatch.setattr(detector.storage,'is_enabled',lambda *_:True)
    monkeypatch.setattr(detector.B,'observe',lambda *a,**kw:{})
    monkeypatch.setattr(detector,'evaluate',lambda *a,**kw:{'identity_strong':True,'is_spam':True})
    async def get_permissions(chat,user): return SimpleNamespace(is_admin=True)
    bot=SimpleNamespace(bot_account_id=999,client=SimpleNamespace(get_permissions=get_permissions))
    user=SimpleNamespace(id=222,username='promobot',first_name='تبلیغ')
    event=SimpleNamespace(is_private=False,message=SimpleNamespace(id=100,message='تبلیغ'))
    assert asyncio.run(detector.guard_message(bot,event,-123,222,user,100)) is False


def test_ad_guard_fails_open_when_role_is_unknown(monkeypatch):
    from modules.ad_spam_guard import detector
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    monkeypatch.setattr(detector.storage,'is_enabled',lambda *_:True)
    monkeypatch.setattr(detector.B,'observe',lambda *a,**kw:{})
    monkeypatch.setattr(detector,'evaluate',lambda *a,**kw:{'identity_strong':True,'is_spam':True})
    async def get_permissions(chat,user): raise RuntimeError('no connection')
    bot=SimpleNamespace(bot_account_id=999,client=SimpleNamespace(get_permissions=get_permissions))
    user=SimpleNamespace(id=223,username='promobot',first_name='تبلیغ')
    event=SimpleNamespace(is_private=False,message=SimpleNamespace(id=100,message='تبلیغ'))
    assert asyncio.run(detector.guard_message(bot,event,-123,223,user,100)) is False


def test_big_spam_cleanup_never_deletes_native_admin(tmp_path, monkeypatch):
    chat=-1_000_000_922_108
    bot,deleted,tracker,actions=_setup_scenario(tmp_path,monkeypatch,chat)
    monkeypatch.setenv('BOT_NATIVE_ADMIN_EXEMPT','1')
    key=(normalize_group_id(chat),str(440044))
    incident=handler._big_spam_incident(bot,key,{1,2,3})
    async def run():
        await handler._drain_big_spam_incident(bot,SimpleNamespace(sender=_user()),chat,440044,incident)
        assert not deleted
        assert key not in bot._big_spam_incidents
    asyncio.run(run())
