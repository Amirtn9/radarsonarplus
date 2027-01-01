"""Alert reliability regressions: classification, rule semantics, routing, digest idempotency."""
import ast
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_postgres_workflow import isolated_database  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]
DSN = os.getenv('SONAR_TEST_DB_DSN')


# ---------------------------------------------------------------------------
# WebSocket stats classification: only transport failures mean "Offline"
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(('error', 'status'), [
    ('os_error: [Errno 111] Connection refused', 'Offline'),
    ('os_error: [Errno -2] Name or service not known', 'Offline'),
    ('timeout', 'Unknown'),
    ('connection_closed: no close frame received', 'Unknown'),
    ('invalid_status_code: 200', 'Unknown'),
    ('ws_error: token rejected', 'Unknown'),
    ('Agent is not TLS-enrolled; reinstall/repair the agent', 'Unknown'),
    ('websockets library is not installed', 'Unknown'),
])
async def test_ws_agent_errors_only_mark_offline_for_transport_failures(monkeypatch, error, status):
    from core import ServerMonitor

    async def request(*args, **kwargs):
        return {'error': error}

    monkeypatch.setattr(ServerMonitor, 'ws_send_command', request)
    result = await ServerMonitor.check_full_stats_ws('127.0.0.1', 8080, '')
    assert result['status'] == status
    assert result['error'] == error
    for key in ('cpu', 'ram', 'uptime_sec'):
        assert key not in result


@pytest.mark.asyncio
async def test_agent_transport_failure_falls_back_to_ssh_result(monkeypatch):
    from core import ServerMonitor
    from server_stats import StatsManager

    async def ws(*args, **kwargs):
        return {'status': 'Unknown', 'error': 'invalid_status_code: 200'}

    monkeypatch.setattr(ServerMonitor, 'check_full_stats_ws', ws)
    monkeypatch.setattr(ServerMonitor, 'check_full_stats',
                        lambda *a: {'status': 'Online', 'cpu': 1.5, 'ram': 2.5})
    result = await StatsManager.check_full_stats('127.0.0.1', 22, 'test', '')
    assert result['status'] == 'Online' and result['transport'] == 'ssh'


# ---------------------------------------------------------------------------
# Notification rules: only explicit "notify" rules may silence an alert
# ---------------------------------------------------------------------------
class _RuleDB:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=(), fetch=None):
        assert "action='notify'" in sql
        event = params[1]
        return [row for row in self.rows if row['event'] == event]


def _should_notify(rows, event):
    tree = ast.parse((ROOT / 'pro_store.py').read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'ProStore')
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'should_notify')
    scope = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'pro_store.py', 'exec'), scope)
    return scope['should_notify'](SimpleNamespace(db=_RuleDB(rows)), 7, event)


def test_digest_rule_never_silences_immediate_notifications():
    rows = [{'event': 'server_down', 'action': 'digest', 'enabled': True}]
    assert _should_notify(rows, 'server_down') is True


def test_explicit_disabled_notify_rule_silences_and_enabled_restores():
    rows = [{'event': 'server_down', 'action': 'notify', 'enabled': False}]
    assert _should_notify(rows, 'server_down') is False
    rows[0]['enabled'] = True
    assert _should_notify(rows, 'server_down') is True


def test_rule_for_another_event_does_not_affect_this_event():
    rows = [{'event': 'recovery', 'action': 'notify', 'enabled': False}]
    assert _should_notify(rows, 'server_down') is True


# ---------------------------------------------------------------------------
# Delivery usage mapping (deterministic if/elif chain in flush_notifications)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(('event', 'expected'), [
    ('server_down', 'server_down'), ('config_down', 'config_down'), ('config_recovery', 'config_recovery'),
    ('recovery', 'server_recovery'), ('config_score', 'configs'), ('service_failure', 'monitoring'),
    ('config_report', 'config_report'), ('server_report', 'report'), ('digest', 'report'), ('other', 'servers'),
])
def test_outbox_event_usage_routing(event, expected):
    source = (ROOT / 'service_jobs.py').read_text()
    fn = next(n for n in ast.walk(ast.parse(source))
              if isinstance(n, ast.AsyncFunctionDef) and n.name == 'flush_notifications')
    chain = next(n for n in ast.walk(fn) if isinstance(n, ast.If)
                 and 'event' in ast.unparse(n.test) and "'monitoring'" in ast.unparse(n))
    scope = {'event': event}
    exec(compile(ast.Module(body=[chain], type_ignores=[]), 'service_jobs.py', 'exec'), scope)
    assert scope['usage'] == expected


# ---------------------------------------------------------------------------
# PostgreSQL-backed checks
# ---------------------------------------------------------------------------
pg = pytest.mark.skipif(not DSN, reason='SONAR_TEST_DB_DSN is required for real PostgreSQL tests')


@pytest.fixture
def database(isolated_database):
    from schema_migrations import run_startup_migrations
    db, _ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Alert owner')")
    yield db


@pg
def test_should_notify_database_semantics(database):
    from pro_store import ProStore
    pro = ProStore(database)
    database.execute("INSERT INTO pro_preferences(owner_id) VALUES(901)")
    assert pro.should_notify(901, 'server_down') is True
    pro.set_rule(901, 901, 'server_down', 'digest', True)
    assert pro.should_notify(901, 'server_down') is True, 'a digest rule must not mute alerts'
    pro.set_rule(901, 901, 'server_down', 'notify', False)
    assert pro.should_notify(901, 'server_down') is False
    pro.set_rule(901, 901, 'server_down', 'notify', True)
    assert pro.should_notify(901, 'server_down') is True


@pg
def test_digest_is_enqueued_once_per_day(database):
    from pro_store import ProStore
    pro = ProStore(database)
    database.execute("INSERT INTO pro_preferences(owner_id,daily_digest) VALUES(901,TRUE)")
    assert pro.enqueue_digest(901, '📊 گزارش روزانه') is True
    assert pro.enqueue_digest(901, '📊 گزارش روزانه') is True
    rows = database.execute("SELECT event_key,event_type,message FROM pro_notification_outbox WHERE owner_id=901", fetch='all')
    assert len(rows) == 1 and rows[0]['event_type'] == 'digest'
    assert pro.digest_due() == []
    database.execute("UPDATE pro_preferences SET last_digest_date=CURRENT_DATE-1 WHERE owner_id=901")
    database.execute("UPDATE pro_notification_outbox SET event_key='digest:901:previous-day' WHERE owner_id=901")
    assert [r['owner_id'] for r in pro.digest_due()] == [901]
    assert pro.enqueue_digest(901, '📊 گزارش روزانه') is True
    assert database.execute("SELECT COUNT(*) n FROM pro_notification_outbox WHERE owner_id=901", fetch='one')['n'] == 2


@pg
def test_digest_without_preferences_row_is_not_queued(database):
    from pro_store import ProStore
    assert ProStore(database).enqueue_digest(901, 'x') is False
    assert database.execute("SELECT COUNT(*) n FROM pro_notification_outbox", fetch='one')['n'] == 0


@pg
def test_config_report_routes_to_report_destination(database):
    from pro_store import ProStore
    from service_jobs import flush_notifications
    pro = ProStore(database)
    database.execute("INSERT INTO pro_preferences(owner_id) VALUES(901)")
    database.execute("INSERT INTO config_alert_settings(owner_id,report_enabled) VALUES(901,TRUE)")
    report_chat, configs_chat = -9011, -9012
    database.execute("INSERT INTO channels(owner_id,name,chat_id,usage_type,categories) VALUES(901,'reports',%s,'report',ARRAY['report'])", (report_chat,))
    database.execute("INSERT INTO channels(owner_id,name,chat_id,usage_type,categories) VALUES(901,'configs',%s,'configs',ARRAY['configs'])", (configs_chat,))
    database.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                        VALUES(901,'config-report:901:fixture','config_report','📋 گزارش دوره‌ای')""")
    sent = []

    async def send_message(**kwargs):
        sent.append(kwargs)

    asyncio.run(flush_notifications(SimpleNamespace(bot=SimpleNamespace(send_message=send_message)), pro))
    assert [m['chat_id'] for m in sent] == [report_chat], 'config reports must reach the «گزارش‌ها» destination only'
    assert database.execute("SELECT sent_at FROM pro_notification_outbox WHERE owner_id=901", fetch='one')['sent_at'] is not None


@pg
def test_digest_outbox_event_routes_to_report_destination(database):
    from pro_store import ProStore
    from service_jobs import flush_notifications
    pro = ProStore(database)
    database.execute("INSERT INTO pro_preferences(owner_id,daily_digest) VALUES(901,TRUE)")
    report_chat = -9021
    database.execute("INSERT INTO channels(owner_id,name,chat_id,usage_type,categories) VALUES(901,'reports',%s,'report',ARRAY['report'])", (report_chat,))
    assert pro.enqueue_digest(901, '📊 گزارش روزانه سونار')
    sent = []

    async def send_message(**kwargs):
        sent.append(kwargs)

    asyncio.run(flush_notifications(SimpleNamespace(bot=SimpleNamespace(send_message=send_message)), pro))
    assert [m['chat_id'] for m in sent] == [report_chat]
    assert sent[0]['text'].startswith('📊 گزارش روزانه سونار')


@pg
def test_disabled_notify_rule_skips_outbox_but_keeps_record(database):
    from pro_store import ProStore
    from service_jobs import flush_notifications
    pro = ProStore(database)
    database.execute("INSERT INTO pro_preferences(owner_id) VALUES(901)")
    pro.set_rule(901, 901, 'server_down', 'notify', False)
    pro.set_rule(901, 901, 'server_down', 'digest', True)
    database.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                        VALUES(901,'server:1:1','server_down','🚨 سرور قطع شد')""")
    sent = []

    async def send_message(**kwargs):
        sent.append(kwargs)

    asyncio.run(flush_notifications(SimpleNamespace(bot=SimpleNamespace(send_message=send_message)), pro))
    assert sent == []
    row = database.execute("SELECT sent_at,skipped_at FROM pro_notification_outbox WHERE owner_id=901", fetch='one')
    assert row['sent_at'] is None and row['skipped_at'] is not None


@pg
def test_outbox_dead_letter_after_configured_attempts(database):
    from service_jobs import mark_notification, claim_notifications
    from pro_store import ProStore
    pro = ProStore(database)
    database.execute("INSERT INTO pro_preferences(owner_id) VALUES(901)")
    ident = database.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
        VALUES(901,'server:2:1','server_down','x') RETURNING id""", fetch='one')['id']
    for _ in range(7):
        mark_notification(pro.db, ident, 'failed')
    row = database.execute("SELECT attempts,dead_at FROM pro_notification_outbox WHERE id=%s", (ident,), fetch='one')
    assert row['attempts'] == 7 and row['dead_at'] is not None
    assert all(r['id'] != ident for r in claim_notifications(pro.db))


@pg
def test_quiet_server_notification_is_retained_not_lost(database):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from pro_store import ProStore
    from service_jobs import flush_notifications
    pro = ProStore(database)
    now = datetime.now(ZoneInfo('Asia/Tehran'))
    quiet_start = (now.hour - 1) % 24
    database.execute("""INSERT INTO pro_preferences(owner_id,quiet_start,quiet_end,timezone)
                        VALUES(901,%s,%s,'Asia/Tehran')""", (quiet_start, (now.hour + 1) % 24))
    database.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                        VALUES(901,'server:3:1','server_down','🚨 سرور قطع شد')""")
    sent = []

    async def send_message(**kwargs):
        sent.append(kwargs)

    asyncio.run(flush_notifications(SimpleNamespace(bot=SimpleNamespace(send_message=send_message)), pro))
    assert sent == []
    row = database.execute("SELECT sent_at,skipped_at,claimed_until,next_attempt_at>NOW() later FROM pro_notification_outbox WHERE owner_id=901", fetch='one')
    assert row['sent_at'] is None and row['skipped_at'] is None and row['claimed_until'] is None and row['later']
    database.execute("UPDATE pro_preferences SET quiet_start=NULL,quiet_end=NULL WHERE owner_id=901")
    database.execute("UPDATE pro_notification_outbox SET next_attempt_at=NOW() WHERE owner_id=901")
    asyncio.run(flush_notifications(SimpleNamespace(bot=SimpleNamespace(send_message=send_message)), pro))
    assert len(sent) == 1 and sent[0]['chat_id'] == 901


@pytest.mark.parametrize(('usage','expected_topic'),[('config_report',11),('config_down',12),('config_recovery',12),('server_report',13)])
def test_explicit_config_group_topics_are_honored_without_stealing_server_reports(usage,expected_topic):
    from notifications import send_notification
    rows=[dict(chat_id=-9001,topic_id=11,usage_type='config_report'),
          dict(chat_id=-9001,topic_id=12,usage_type='config_alert'),
          dict(chat_id=-9001,topic_id=13,usage_type='report')]
    sent=[]
    async def send_message(**kwargs):sent.append(kwargs)
    db=SimpleNamespace(get_user_channels=lambda owner: rows)
    context=SimpleNamespace(bot=SimpleNamespace(send_message=send_message))
    assert asyncio.run(send_notification(context,901,'fixture',usage,db=db))
    assert [m['message_thread_id'] for m in sent]==[expected_topic]


def test_config_topic_does_not_hide_another_report_channel():
    from notifications import send_notification
    rows=[dict(chat_id=-901,topic_id=11,usage_type='config_report'),
          dict(chat_id=-901,topic_id=13,usage_type='report'),
          dict(chat_id=-902,topic_id=0,usage_type='report'),
          dict(chat_id=-903,topic_id=0,usage_type='down')]
    sent=[]
    async def send_message(**kw):
        sent.append((kw['chat_id'],kw.get('message_thread_id')))
    db=SimpleNamespace(get_user_channels=lambda owner:rows)
    assert asyncio.run(send_notification(SimpleNamespace(bot=SimpleNamespace(send_message=send_message)),901,'fixture','config_report',db=db))
    assert sorted(sent)==[(-902,None),(-901,11)]


def test_checkhost_freshness_and_loss_labels():
    from datetime import datetime,timedelta,timezone
    from report_delivery import checkhost_summary
    now=datetime.now(timezone.utc)
    assert 'غیرفعال' in checkhost_summary(None,now)
    for loss,label in [(0,'بدون اختلال'),(18,'افت جزئی'),(25,'اختلال محتمل'),(None,'نامشخص')]:
        assert label in checkhost_summary(dict(loss=loss,measured=now),now)
    assert 'تازه موجود نیست' in checkhost_summary(dict(loss=0,measured=now-timedelta(hours=1)),now)


@pg
def test_subscription_only_report_delivery_retry(database,monkeypatch):
    import cronjobs,tunnel_logic,pro_store
    from unittest.mock import AsyncMock
    monkeypatch.setattr(cronjobs,'db',database)
    monkeypatch.setattr(pro_store.ProStore,'rankings',lambda *a:[])
    monkeypatch.setattr(tunnel_logic.tunnel_manager,'_get_active_monitor',lambda uid:None)
    database.set_setting(901,'config_report_interval','60')
    database.execute("""INSERT INTO tunnel_configs(owner_id,type,name,link,last_status,monitoring_enabled)
        VALUES(901,'sub_item','sample','fixture.invalid','OK',TRUE)""")
    send=AsyncMock(side_effect=[False,True])
    monkeypatch.setattr(cronjobs,'send_notification',send)
    asyncio.run(cronjobs.monitor_tunnels_job(None))
    assert send.await_count==1 and 'اعضای اشتراک' in send.call_args.args[2]
    assert not database.get_setting(901,'last_config_report_at')
    asyncio.run(cronjobs.monitor_tunnels_job(None))
    assert send.await_count==1
    database.set_setting(901,'last_config_attempt_at','')
    asyncio.run(cronjobs.monitor_tunnels_job(None))
    assert send.await_count==2 and database.get_setting(901,'last_config_report_at')
