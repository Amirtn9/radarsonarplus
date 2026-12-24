"""Bounded multi-region probes, incident lifecycle and opt-in digest jobs.
Never executes remote shell commands. DB and scoring work run off asyncio loop.
"""
from __future__ import annotations
import asyncio
import logging
import math
import os
import re
import hashlib
from datetime import datetime,timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pro_store import ProStore
from pro_scoring import likely_cause,score_config
from tunnel_logic import tunnel_manager
from settings import SUPER_ADMIN_ID

log=logging.getLogger(__name__)
store=ProStore()
_RUNNING=set()


def _snapshot():
    """Durable keyset cursor: never starve owners beyond the first SQL page.

    A bounded batch is allocated per job invocation; job queue runs one worker.
    """
    batch=max(1,min(100,int(os.getenv('SONAR_PROBE_OWNER_BATCH','10'))))
    with store.db.get_connection() as (conn,cur):
        cur.execute("""SELECT s.id,s.ip,s.ws_port,s.password,s.name,s.location_type,s.owner_id
                       FROM servers s WHERE s.is_monitor_node=1 AND s.is_active=1
                       ORDER BY s.id""")
        monitors=[dict(r) for r in cur.fetchall()]
        cur.execute("""INSERT INTO pro_job_cursors(name,last_id) VALUES('multi_probe',0)
                    ON CONFLICT DO NOTHING""")
        cur.execute("SELECT last_id FROM pro_job_cursors WHERE name='multi_probe' FOR UPDATE")
        last_id=int(cur.fetchone()['last_id'])
        cur.execute("""SELECT p.owner_id FROM pro_preferences p JOIN users u ON u.user_id=p.owner_id
            WHERE p.multi_probe=TRUE AND u.is_banned=0 AND p.owner_id>%s
            ORDER BY p.owner_id LIMIT %s""",(last_id,batch))
        users=[int(r['owner_id']) for r in cur.fetchall()]
        if len(users)<batch:
            cur.execute("""SELECT p.owner_id FROM pro_preferences p JOIN users u ON u.user_id=p.owner_id
                WHERE p.multi_probe=TRUE AND u.is_banned=0 AND p.owner_id<=%s
                ORDER BY p.owner_id LIMIT %s""",(last_id,batch-len(users)))
            users.extend(int(r['owner_id']) for r in cur.fetchall())
        if users:
            cur.execute("UPDATE pro_job_cursors SET last_id=%s,updated_at=NOW() WHERE name='multi_probe'",(users[-1],))
        conn.commit()
        return monitors,users


def _rotate_monitors(uid, monitors, limit=2):
    """Persist per-owner monitor rotation so restarts cannot starve later nodes."""
    if not monitors:return []
    monitors=sorted(monitors,key=lambda row:row['id'])
    key=f'multi_mon:{int(uid)}'
    with store.db.get_connection() as (conn,cur):
        cur.execute("""INSERT INTO pro_job_cursors(name,last_id) VALUES(%s,0)
            ON CONFLICT DO NOTHING""",(key,))
        cur.execute('SELECT last_id FROM pro_job_cursors WHERE name=%s FOR UPDATE',(key,))
        last_id=int(cur.fetchone()['last_id'])
        after=[item for item in monitors if item['id']>last_id]
        before=[item for item in monitors if item['id']<=last_id]
        chosen=(after+before)[:min(limit,len(monitors))]
        cur.execute('UPDATE pro_job_cursors SET last_id=%s,updated_at=NOW() WHERE name=%s',
                    (chosen[-1]['id'],key))
        conn.commit()
    return chosen


def _select_configs(uid):
    """Durable, bounded config keyset selection; safe across bot restarts."""
    key=f'multi_cfg:{int(uid)}'
    with store.db.get_connection() as (conn,cur):
        cur.execute("INSERT INTO pro_job_cursors(name,last_id) VALUES(%s,0) ON CONFLICT DO NOTHING",(key,))
        cur.execute('SELECT last_id FROM pro_job_cursors WHERE name=%s FOR UPDATE',(key,))
        last=int(cur.fetchone()['last_id'])
        cur.execute("""SELECT id,link,config_revision FROM tunnel_configs
            WHERE owner_id=%s AND monitoring_enabled=TRUE AND sonar_monitor_allowed(owner_id,'configs',id) AND type IN ('single','sub_item','json') AND id>%s
            ORDER BY id LIMIT 8""",(uid,last))
        rows=[dict(r) for r in cur.fetchall()]
        if len(rows)<8:
            cur.execute("""SELECT id,link,config_revision FROM tunnel_configs
                WHERE owner_id=%s AND monitoring_enabled=TRUE AND sonar_monitor_allowed(owner_id,'configs',id) AND type IN ('single','sub_item','json') AND id<=%s
                ORDER BY id LIMIT %s""",(uid,last,8-len(rows)))
            rows.extend(dict(r) for r in cur.fetchall())
        if rows:
            cur.execute('UPDATE pro_job_cursors SET last_id=%s,updated_at=NOW() WHERE name=%s',
                        (rows[-1]['id'],key))
        conn.commit()
        return rows


def _parse_speed(v):
    try:
        if isinstance(v,(int,float)):return max(0,float(v))
        m=re.match(r'^\s*(\d+(?:\.\d+)?)\s*(k|m|g)?bps',str(v),re.I)
        if not m:return None
        return float(m.group(1))*{'k':.001,'m':1,'g':1000,None:1}[m.group(2).lower() if m.group(2) else None]
    except (ValueError,OverflowError):return None


def _record(uid,cid,region,data,pro=None,expected_revision=None):
    pro=pro or store
    if not isinstance(data,dict) or data.get('status') not in ('OK','Fail'):
        return None
    ok=data['status']=='OK'
    try:ping=float(data.get('ping') or 0) if ok else None
    except (ValueError,TypeError):ping=None
    try:jitter=float(data.get('jitter') or 0) if ok else None
    except (ValueError,TypeError):jitter=None
    if ok and (ping is None or jitter is None or not math.isfinite(ping) or not math.isfinite(jitter) or ping<=0 or jitter<0):
        return None
    # The latest status, sample, and incident use the same locked revision.
    region = str(region)[:80]
    incident_key = 'probe_'+hashlib.sha256(region.encode()).hexdigest()[:12]
    incident = None
    with pro.db.get_connection() as (conn,cur):
        cur.execute('SELECT config_revision,catalog_changed_at FROM tunnel_configs WHERE id=%s AND owner_id=%s FOR NO KEY UPDATE',
                    (cid,uid))
        config = cur.fetchone()
        if expected_revision is not None and (not config or config['config_revision'] != expected_revision):
            from user_errors import UserError
            raise UserError('CONFIG_CHANGED_DURING_PROBE')
        if not config:
            return None
        cur.execute('''INSERT INTO pro_metrics(owner_id,config_id,region,ok,ping,jitter,down_mbps,up_mbps)
            SELECT owner_id,id,%s,%s,%s,%s,%s,%s FROM tunnel_configs WHERE id=%s AND owner_id=%s''',
            (region,ok,ping,jitter,_parse_speed(data.get('down')) if ok else None,
             _parse_speed(data.get('up')) if ok else None,cid,uid))
        if cur.rowcount!=1:
            conn.rollback()
            return None
        cur.execute('''UPDATE tunnel_configs SET last_status=%s,last_ping=%s,last_jitter=%s,
            quality_score=%s,last_speed_down=%s,last_speed_up=%s WHERE id=%s AND owner_id=%s''',
            ('OK' if ok else 'Fail',ping,jitter,round(score_config(ping,jitter,ok,
             success_rate=data.get('success_rate'),sample_count=data.get('sample_count'))/10),
             (f"{data['down']} Mbps" if isinstance(data.get('down'),(int,float)) else str(data['down'])) if data.get('down') is not None else None,
             (f"{data['up']} Mbps" if isinstance(data.get('up'),(int,float)) else str(data['up'])) if data.get('up') is not None else None,cid,uid))
        if ok:
            incident = pro.write_incident(cur,uid,'config',cid,incident_key,f'اختلال کانفیگ #{cid}',active=False)
        else:
            cur.execute('''SELECT ok FROM pro_metrics WHERE owner_id=%s AND config_id=%s AND region=%s
                           AND (%s::timestamptz IS NULL OR measured_at>=%s)
                           ORDER BY id DESC LIMIT 2''',(uid,cid,region,config['catalog_changed_at'],config['catalog_changed_at']))
            latest = cur.fetchall()
            if len(latest)==2 and all(not row['ok'] for row in latest):
                incident = pro.write_incident(cur,uid,'config',cid,incident_key,f'اختلال کانفیگ #{cid} از {region}')
        conn.commit()
    pro.publish_incident(incident,uid,'config',cid,incident_key,active=not ok)
    return dict(incident) if incident else None


def quiet_now(prefs):
    a,b=prefs.get('quiet_start'),prefs.get('quiet_end')
    if a is None or b is None or a==b:return False
    try:
        tz=ZoneInfo(prefs.get('timezone') or 'UTC')
    except (ZoneInfoNotFoundError,ValueError,TypeError):
        tz=timezone.utc
    hour=datetime.now(tz).hour
    return a<=hour<b if a<b else hour>=a or hour<b

async def _do_probe(uid,cfg,monitor,sem,user_sem,context=None):
    async with user_sem:
        async with sem:
            try:
                ok,data=await asyncio.wait_for(tunnel_manager._test_via_ws(monitor,cfg['link'],size=.25,timeout=65,owner_id=uid),timeout=85)
                result=data if ok and isinstance(data,dict) else {'status':'Unknown'}
            except Exception:
                result={'status':'Unknown'}
            region=f"{monitor.get('location_type') or 'unknown'}:{monitor.get('name') or monitor['id']}:{monitor['id']}"[:80]
            try:
                await asyncio.to_thread(_record,uid,cfg['id'],region,result,expected_revision=cfg['config_revision'])
            except Exception:log.exception('Probe persistence error user=%s config=%s',uid,cfg['id'])


async def multi_probe_job(context):
    if 'probe' in _RUNNING:return
    _RUNNING.add('probe')
    try:
        monitors,users=await asyncio.to_thread(_snapshot)
        if not monitors or not users:return
        # _snapshot already claims a bounded and fair persisted owner batch.
        global_sem=asyncio.Semaphore(6)
        # Round robin users: don't let one owner's batch block every other owner.
        user_jobs=[]
        for uid in users:
            allowed,_=await asyncio.to_thread(store.db.check_access,uid)
            if not allowed:continue
            configs=await asyncio.to_thread(_select_configs,uid)
            if not configs:continue
            user_sem=asyncio.Semaphore(2)
            permitted=await asyncio.to_thread(_rotate_monitors,uid,[m for m in monitors if m['owner_id'] in (uid,SUPER_ADMIN_ID)])
            if not permitted:continue
            user_jobs.append((uid,configs,user_sem,permitted))
        # Limit to 2 regions for bounded cost; labels originate from configured monitor nodes.
        workers=[]
        for j in range(max((len(configs) for _,configs,_,_ in user_jobs),default=0)):
            for uid,configs,user_sem,permitted in user_jobs:
                if j<len(configs):
                    for monitor in permitted:
                        workers.append(asyncio.create_task(_do_probe(uid,configs[j],monitor,global_sem,user_sem,context)))
        if workers:await asyncio.gather(*workers,return_exceptions=True)
    except Exception:log.exception('Multi region probe job failed')
    finally:_RUNNING.remove('probe')


async def digest_job(context):
    if 'digest' in _RUNNING:return
    _RUNNING.add('digest')
    try:
        rows=await asyncio.to_thread(store.digest_due)
        for r in rows:
            uid=r['owner_id']
            try:
                allowed,_=await asyncio.to_thread(store.db.check_access,uid)
                if not allowed:continue
                data=await asyncio.to_thread(store.summary,uid)
                c=data['configs'];s=data['servers']
                msg=(f'📊 گزارش روزانه سونار\n🖥 سرور: {s["active"]}/{s["total"]} فعال\n'
                     f'🧩 کانفیگ: {c["healthy"]}/{c["total"]} سالم\n'
                     f'🚨 رخداد باز: {data["incidents"]}')
                # Durable, once-per-day enqueue; delivery (quiet hours, channel
                # routing, retries, deduplication) happens in the outbox flush.
                await asyncio.to_thread(store.enqueue_digest,uid,msg)
            except Exception:log.exception('Daily digest failed for %s',uid)
        if rows and context is not None:
            from service_jobs import flush_notifications
            await flush_notifications(context,store)
    finally:_RUNNING.remove('digest')

async def cleanup_job(context):
    try:
        await asyncio.to_thread(store.cleanup)
        from service_monitor import ServiceStore
        await asyncio.to_thread(ServiceStore(store).cleanup)
    except Exception:log.exception('Pro retention cleanup failed')
