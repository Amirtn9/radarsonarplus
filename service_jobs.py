"""Deliver durable monitor notifications; no state is lost during quiet hours.

The outbox is at-least-once: a process crash *after* Telegram accepts a message
but before acknowledging SQL may lead to a duplicate. The event ID is included
for de-duplication and operational traceability.
"""
from __future__ import annotations
import asyncio
import logging
from service_monitor import ServiceStore
from service_probes import check, ProbeResult
from pro_store import ProStore
from pro_jobs import quiet_now
from notifications import send_notification

log=logging.getLogger(__name__)
_running=False


_DUE_NOTIFICATIONS = """FROM pro_notification_outbox o
           WHERE sent_at IS NULL AND skipped_at IS NULL AND dead_at IS NULL
             AND next_attempt_at<=NOW() AND (claimed_until IS NULL OR claimed_until<NOW())
             AND ((o.event_key NOT LIKE 'server:%%' AND o.event_key NOT LIKE 'resource:%%' AND o.event_key NOT LIKE 'agent:%%' AND o.event_key NOT LIKE 'quality:%%' AND o.event_key NOT LIKE 'dns:%%' AND o.event_key NOT LIKE 'service:%%' AND o.event_type <> 'config_speed') OR NOT EXISTS (
                 SELECT 1 FROM pro_notification_outbox older
                 WHERE older.owner_id=o.owner_id AND older.id<o.id
                   AND (o.event_type <> 'config_speed' OR older.event_type='config_speed')
                   AND older.sent_at IS NULL AND older.skipped_at IS NULL AND older.dead_at IS NULL
                   AND split_part(older.event_key,':',1)=split_part(o.event_key,':',1)
                   AND split_part(older.event_key,':',2)=split_part(o.event_key,':',2)))
"""


def claim_notifications(db, limit=30):
    """Short lease lets interrupted workers be retried after restart."""
    with db.get_connection() as (conn,cur):
        cur.execute("""SELECT id,owner_id,event_type,event_key,message,attempts """ + _DUE_NOTIFICATIONS + """
           ORDER BY CASE WHEN event_type IN ('agent_down','agent_recovery','server_down','recovery','config_down','config_recovery','service_failure','service_recovery')
                          AND created_at>NOW()-INTERVAL '2 minutes' THEN 0 ELSE 1 END,id
           FOR UPDATE SKIP LOCKED LIMIT %s""",(max(1,min(50,int(limit))),))
        rows=[dict(r) for r in cur.fetchall()]
        for r in rows:
            cur.execute("""UPDATE pro_notification_outbox SET claimed_until=NOW()+INTERVAL '120 seconds'
                WHERE id=%s""",(r['id'],))
        conn.commit()
        return rows


def mark_notification(db,ident,result):
    """No logging of raw provider exception (may include chat identifiers/tokens)."""
    if result=='sent':
        db.execute("""UPDATE pro_notification_outbox SET sent_at=NOW(),claimed_until=NULL,last_error=NULL
            WHERE id=%s AND sent_at IS NULL""",(ident,))
    elif result=='skipped':
        db.execute("""UPDATE pro_notification_outbox SET skipped_at=NOW(),claimed_until=NULL
            WHERE id=%s AND sent_at IS NULL""",(ident,))
    elif result=='quiet':
        db.execute("""UPDATE pro_notification_outbox SET claimed_until=NULL,
            next_attempt_at=NOW()+INTERVAL '60 seconds' WHERE id=%s""",(ident,))
    else:
        db.execute("""UPDATE pro_notification_outbox SET attempts=attempts+1,claimed_until=NULL,
            next_attempt_at=NOW()+((LEAST(3600,30*POWER(2,LEAST(attempts,7))))::INTEGER * INTERVAL '1 second'),
            dead_at=CASE WHEN attempts+1>=7 THEN NOW() ELSE NULL END,
            last_error='TELEGRAM_SEND_FAILED' WHERE id=%s AND sent_at IS NULL""",(ident,))


async def flush_notifications(context, pro=None):
    pro=pro or ProStore()
    batch=await asyncio.to_thread(claim_notifications,pro.db)
    for row in batch:
        ident=row['id'];uid=row['owner_id']
        try:
            allowed,_=await asyncio.to_thread(pro.db.check_access,uid)
            if not allowed:
                await asyncio.to_thread(mark_notification,pro.db,ident,'skipped');continue
            prefs=await asyncio.to_thread(pro.preferences,uid)
            server_preference = {'agent_down':'notify_server_down','agent_recovery':'notify_server_recovery',
                                 'server_down': 'notify_server_down',
                                 'recovery': 'notify_server_recovery'}.get(row['event_type'])
            if server_preference:
                legacy = await asyncio.to_thread(pro.db.get_setting, uid, 'down_alert_enabled')
                if not prefs.get(server_preference, True) or (legacy or '1') != '1':
                    await asyncio.to_thread(mark_notification,pro.db,ident,'skipped');continue
            if quiet_now(prefs):
                await asyncio.to_thread(mark_notification,pro.db,ident,'quiet');continue
            from config_alerts import delivery_policy
            enabled, quiet=await asyncio.to_thread(delivery_policy,pro.db,uid,row['event_type'],row.get('event_key',''))
            if not enabled:
                await asyncio.to_thread(mark_notification,pro.db,ident,'skipped');continue
            if quiet:
                await asyncio.to_thread(mark_notification,pro.db,ident,'quiet');continue
            rule_event={'config_down':'probe_failure','config_recovery':'recovery'}.get(row['event_type'],row['event_type'])
            if not await asyncio.to_thread(pro.should_notify,uid,rule_event):
                await asyncio.to_thread(mark_notification,pro.db,ident,'skipped');continue
            event = row['event_type']
            if event in ('agent_down','agent_recovery'):
                usage='server_down' if event=='agent_down' else 'server_recovery'
            elif event.startswith(('resource_','quality_')):
                usage = 'resource'
            elif event in ('server_down', 'config_down', 'config_recovery', 'config_unmeasured', 'config_measured'):
                usage = event
            elif event == 'recovery':
                usage = 'server_recovery'
            elif event == 'config_report':
                # Dedicated config forum topic if configured; generic report fallback.
                usage = 'config_report'
            elif event in ('server_report', 'digest'):
                usage = 'report'
            elif event.startswith('config_'):
                usage = 'configs'
            elif event.startswith('service_'):
                usage = 'monitoring'
            else:
                usage = 'servers'
            delivered = await send_notification(context, uid, f'{row["message"]}\nرویداد #{ident}',
                                                usage, db=pro.db, event_key='outbox:'+str(ident))
            if not delivered:
                raise RuntimeError('NO_TELEGRAM_DESTINATION_DELIVERED')
        except Exception:
            log.warning('Delivery deferred: event_id=%s',ident)
            await asyncio.to_thread(mark_notification,pro.db,ident,'failed')
        else:
            await asyncio.to_thread(mark_notification,pro.db,ident,'sent')


async def service_check_job(context,db=None):
    global _running
    if _running:return
    _running=True
    try:
        store=ServiceStore(ProStore(db))
        due=await asyncio.to_thread(store.claim,5)
        semaphore=asyncio.Semaphore(5)
        async def process(item):
            async with semaphore:
                owner=item['owner_id']
                try:
                    allowed,_=await asyncio.to_thread(store.db.check_access,owner)
                    if not allowed:return
                    try:
                        result=await asyncio.wait_for(
                            asyncio.to_thread(check,item['kind'],item['target'],item['timeout_seconds'],item['expected_status']),
                            timeout=item['timeout_seconds']+8)
                    except asyncio.TimeoutError:
                        result=ProbeResult(False,None,'Probe timeout')
                    from regional_monitor import check_regions
                    regional={'central':result}
                    result=await check_regions(store.db,item,result,regional=regional)
                    await asyncio.to_thread(store.record,item,result,regional=regional)
                except Exception:
                    log.exception('Uptime job failed id=%s',item.get('id'))
        await asyncio.gather(*(process(row) for row in due),return_exceptions=True)
        from retention import sweep
        await asyncio.to_thread(sweep,store.db)
        # Flush independently of transitions; due may be empty after quiet hours.
        if context is not None:await flush_notifications(context,store.pro)
    except Exception:log.exception('Service monitor cycle failed')
    finally:_running=False


async def web_heartbeat_worker(db,stop):
    from cronjobs import quick_heartbeat_job
    while not stop.is_set():
        started=asyncio.get_running_loop().time()
        try:
            await quick_heartbeat_job(None, database=db)
        except Exception as exc:
            log.warning("Web heartbeat unavailable: %s",type(exc).__name__)
        delay=max(1,10-(asyncio.get_running_loop().time()-started))
        try:await asyncio.wait_for(stop.wait(),timeout=delay)
        except asyncio.TimeoutError:pass


async def web_worker(db,stop):
    while not stop.is_set():
        try:
            await service_check_job(None,db)
        except Exception:
            log.warning('Web monitoring unavailable')
        try:await asyncio.wait_for(stop.wait(),timeout=15)
        except asyncio.TimeoutError:pass


async def web_notification_worker(db,stop,get_token):
    from types import SimpleNamespace
    from bot_emoji import themed_bot
    while not stop.is_set():
        try:
            token=get_token()
            pending=token and await asyncio.to_thread(
                db.execute,"SELECT 1 "+_DUE_NOTIFICATIONS+" LIMIT 1",(), 'one')
            if pending:
                async with await themed_bot(token,db) as bot:await flush_notifications(SimpleNamespace(bot=bot),ProStore(db))
        except asyncio.CancelledError:raise
        except Exception:log.warning('Web notification delivery unavailable')
        try:await asyncio.wait_for(stop.wait(),timeout=3)
        except asyncio.TimeoutError:pass
