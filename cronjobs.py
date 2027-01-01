import logging
import asyncio
import time
import json
import html
import shlex
import socket
import os
import subprocess
import datetime as dt
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
import logging

logger = logging.getLogger('ws_client')  # ✅ خودکار به سیستم متصل می‌شه

# ✅ جمع‌آوری لاگ‌های WS (بدون ارجاع به متغیرهای تعریف‌نشده در سطح ماژول)
try:
    logger.debug("WS module initialized (ip=%s, port=%s)", locals().get('ip'), locals().get('port'))
except Exception:
    pass
try:
    logger.debug("WebSocket error hook ready")
except Exception:
    pass
# --- Local Modules ---
from alerts import AlertManager
from telegram.ext import ContextTypes
from server_stats import StatsManager
import keyboard
from database import Database
from settings import (
    SUPER_ADMIN_ID, AGENT_FILE_PATH,
    SUBSCRIPTION_PLANS, DB_NAME, KEY_FILE, DB_CONFIG, AGENT_PORT
)
from core import (
    ServerMonitor, get_jalali_str, extract_safe_json, 
    get_tehran_datetime, sec
)
from cryptography.fernet import Fernet

# ==============================================================================
# ⚙️ CONFIGURATION & GLOBALS
# ==============================================================================
logger = logging.getLogger(__name__)
db = Database()

# 🔧 نسخه ۴.۲: استخر مشترک پروژه (قبلاً یک استخر ۱۰ تایی جدا بود)
from runtime import SHARED_EXECUTOR, run_sync, spawn_background
from notifications import send_notification
EXECUTOR = SHARED_EXECUTOR

DAILY_REPORT_USAGE = {}
TUNNEL_FAIL_STREAKS = {}
IS_SYSTEM_INITIALIZED = False
_RESOURCE_RUNNING=set()
_RESOURCE_LIMIT=asyncio.Semaphore(8)
LAST_SERVER_REPORT_MIN = {}
LAST_CONFIG_REPORT_MIN = {}

# ==============================================================================
# 🔄 SCHEDULED JOBS
# ==============================================================================

async def global_monitor_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        servers=await run_sync(db.get_active_servers)
        for srv in servers:
            sid=srv['id']
            if sid not in _RESOURCE_RUNNING:
                _RESOURCE_RUNNING.add(sid)
                spawn_background(context,check_single_server_resources(context,dict(srv)),name=f'server-monitor-{sid}')
    except Exception as exc:
        logger.error('Resource scheduler failed: %s',type(exc).__name__)

async def check_single_server_resources(context, srv):
    sid,owner=srv['id'],srv['owner_id']
    try:
        allowed,_=await run_sync(db.check_access,owner,SUPER_ADMIN_ID)
        if not allowed:return
        from notification_api import claim_sample
        async with _RESOURCE_LIMIT:
            lease=await run_sync(claim_sample,db,sid)
            if not lease:return
            srv=dict(srv,_sample_lease=lease)
            stats=await StatsManager.check_full_stats(srv['ip'],srv['port'],srv['username'],sec.decrypt(srv.get('password') or ''),ws_port=srv.get('ws_port'))
        if not await run_sync(db.persist_server_observation,srv,stats):
            return
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error('Resource monitor failed server=%s type=%s',sid,type(exc).__name__)
    finally:
        _RESOURCE_RUNNING.discard(sid)

# Safe, bounded background work; prevent overlapping job runs.
_ACTIVE_JOB_TYPES = set()

async def _settings_snapshot():
    def _query():
        with db.get_connection() as (conn, cur):
            cur.execute("SELECT owner_id,key,value FROM settings")
            return cur.fetchall()
    rows = await asyncio.get_running_loop().run_in_executor(EXECUTOR, _query)
    results = {}
    for row in rows:
        results.setdefault(row['owner_id'], {})[row['key']] = row['value']
    return results


def _datetime_setting(settings, key):
    try:
        return datetime.fromisoformat(settings.get(key, ''))
    except (TypeError, ValueError):
        return datetime.min


async def monitor_tunnels_job(context: ContextTypes.DEFAULT_TYPE):
    """Periodic config testing for users with enabled config report intervals."""
    if 'monitor' in _ACTIVE_JOB_TYPES: return
    _ACTIVE_JOB_TYPES.add('monitor')
    try:
        from tunnel_logic import tunnel_manager
        rows = await asyncio.get_running_loop().run_in_executor(EXECUTOR, _scheduled_items_snapshot)
        settings = await _settings_snapshot()
        now = datetime.now()
        for uid, configs in rows.items():
            allowed, _ = await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.check_access, uid)
            if not allowed: continue
            st = settings.get(uid, {})
            try: interval = int(st.get('config_report_interval', '0'))
            except (ValueError,TypeError): continue
            def age(key):
                previous=_datetime_setting(st,key)
                return ((datetime.now(previous.tzinfo) if previous.tzinfo else now)-previous).total_seconds()
            if interval <= 0 or age('last_config_report_at') < interval * 60 or age('last_config_attempt_at') < 300:
                continue
            try:
                await run_sync(db.set_setting,uid,'last_config_attempt_at',now.isoformat())
                singles=[c for c in configs if c['type']!='sub_item']
                stored=[c for c in configs if c['type']=='sub_item']
                monitor=await run_sync(tunnel_manager._get_active_monitor,uid) if singles else None
                def size_setting(key,default):
                    try:return max(0.0,min(10.0,float(st.get(key,default))))
                    except (ValueError,TypeError):return default
                try:big_interval=max(10,int(st.get('monitor_big_interval','60')))
                except ValueError:big_interval=60
                heavy=age('last_big_test_at')>=big_interval*60
                size=size_setting('monitor_big_size',10.0) if heavy else size_setting('monitor_small_size',0.5)
                report='📡 گزارش دوره‌ای کانفیگ‌ها'
                if singles and monitor:
                    if heavy:await run_sync(db.set_setting,uid,'last_big_test_at',now.isoformat())
                    _, healthy, failed = await tunnel_manager.process_singles_async(singles, monitor, uid=uid,size=size)
                    unknown=len(singles)-healthy-failed
                    report+=f'\nآزمون تازه: {healthy} سالم، {failed} ناموفق، {unknown} نامشخص از {len(singles)} کانفیگ'
                elif singles:
                    report+='\n⚪ نود پایش در دسترس نیست. آزمون تازه انجام نشد.'
                if stored:
                    good=sum(c.get('last_status')=='OK' for c in stored)
                    bad=sum(c.get('last_status')=='Fail' for c in stored)
                    report+=f'\nاعضای اشتراک · آخرین وضعیت ذخیره‌شده، بدون آزمون تازه: {good} سالم، {bad} ناموفق، {len(stored)-good-bad} نامشخص'
                try:
                    from pro_store import ProStore
                    ranks=await run_sync(ProStore().rankings,uid,None,1)
                    if ranks and ranks[0]['score'] is not None:
                        top=ranks[0]
                        report+=f'\n🏆 رتبه اول براساس آخرین سنجش: {top["name"]} | امتیاز {top["score"]}/100'
                        report+='\nℹ️ امتیاز فقط بر مبنای داده‌های موجود است؛ اگر سنجش تازه‌ای نباشد، نتیجه قطعی نیست.'
                except Exception:
                    logger.warning('Config ranking unavailable for scheduled report')
                delivered=await send_notification(context,uid,report,'config_report',db=db)
                if delivered:
                    await run_sync(db.set_setting,uid,'last_config_report_at',now.isoformat())
                else:
                    logger.warning('Scheduled config report undelivered user=%s',uid)
            except Exception:
                logger.exception('Config monitoring failed for %s', uid)
    finally:
        _ACTIVE_JOB_TYPES.discard('monitor')


def _scheduled_items_snapshot():
    with db.get_connection() as (conn, cur):
        cur.execute("SELECT * FROM tunnel_configs WHERE monitoring_enabled=TRUE AND sonar_monitor_allowed(owner_id,'configs',id) AND type IN ('single','json','sub_item') ORDER BY owner_id,id")
        rows = cur.fetchall()
    by_owner = {}
    for row in rows:
        by_owner.setdefault(row['owner_id'], []).append(row)
    return by_owner


async def _exec_user_servers(uid, action, servers=None):
    if servers is None:
        servers = await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.get_all_user_servers, uid)
    allowed = {
        'update': ('DEBIAN_FRONTEND=noninteractive apt-get update -y && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y', 1200),
        'ram': ('sync && echo 3 > /proc/sys/vm/drop_caches', 30),
        'disk': ('apt-get autoremove -y && apt-get clean', 240),
        'full': ('apt-get update -y && apt-get autoremove -y && apt-get clean', 1200),
        'reboot': ('reboot', 30),
    }
    if action not in allowed: raise ValueError('Unsupported global operation')
    cmd, timeout = allowed[action]
    semaphore = asyncio.Semaphore(3)
    async def _one(srv):
        async with semaphore:
            def _owned():
                return db.owns_resource('servers', srv['id'], uid)
            if not await asyncio.get_running_loop().run_in_executor(EXECUTOR, _owned):
                return srv['name'], False, 'ownership denied'
            if not srv.get('is_active'):
                return srv['name'], False, 'inactive'
            try:
                password = sec.decrypt(srv.get('password') or '')
                ok, msg = await ServerMonitor.run_remote_command(srv['ip'], srv['port'], srv['username'], password, cmd, timeout=timeout)
                return srv['name'], ok, msg[-250:]
            except Exception as exc:
                return srv['name'], False, str(exc)[:250]
    return await asyncio.gather(*[_one(srv) for srv in servers])


async def run_global_commands_background(context, uid, servers, action):
    """Implementation of the previously missing bulk-operations handler."""
    try:
        results = await _exec_user_servers(uid, action, servers)
        ok = sum(1 for _, success, _ in results if success)
        detail = '\n'.join(f"{'✅' if good else '❌'} {name}" for name, good, _ in results)
        await context.bot.send_message(uid, f'🌍 نتیجه عملیات {action}: {ok}/{len(results)} موفق\n{detail}'[:4000])
    except Exception:
        logger.exception('Bulk operation failed for %s', uid)
        await context.bot.send_message(uid, '❌ عملیات همگانی ناموفق بود.')


async def auto_scheduler_job(context: ContextTypes.DEFAULT_TYPE):
    """Apply user's configured update and reboot schedules without event-loop blocking."""
    if 'schedule' in _ACTIVE_JOB_TYPES: return
    _ACTIVE_JOB_TYPES.add('schedule')
    try:
        settings = await _settings_snapshot()
        now = get_tehran_datetime().replace(tzinfo=None)
        for uid, st in settings.items():
            allowed, _ = await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.check_access, uid)
            if not allowed: continue
            try:
                interval = int(st.get('auto_update_hours', '0'))
            except ValueError:
                interval = 0
            if interval > 0 and (now - _datetime_setting(st, 'last_auto_update_at')).total_seconds() >= interval*3600:
                await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.set_setting, uid, 'last_auto_update_at', now.isoformat())
                results = await _exec_user_servers(uid, 'update')
                await context.bot.send_message(uid, f'🔄 آپدیت زمان‌بندی‌شده: {sum(ok for _,ok,_ in results)}/{len(results)} سرور')
            reboot = st.get('auto_reboot_config', 'OFF')
            if reboot and reboot != 'OFF':
                try:
                    days_text, hhmm = reboot.split('|')
                    days = int(days_text)
                    scheduled_hour = int(hhmm.split(':')[0])
                    scheduled_minute = int(hhmm.split(':')[1])
                    due = now.replace(hour=scheduled_hour, minute=scheduled_minute, second=0, microsecond=0)
                    last = _datetime_setting(st, 'last_reboot_at')
                    if days > 0 and 0 <= (now-due).total_seconds() < 180 and (now-last).total_seconds() >= days*86400:
                        await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.set_setting, uid, 'last_reboot_at', now.isoformat())
                        await _exec_user_servers(uid, 'reboot')
                except (ValueError, IndexError):
                    logger.warning('Invalid reboot schedule for %s', uid)
    except Exception:
        logger.exception('Auto scheduler failed')
    finally:
        _ACTIVE_JOB_TYPES.discard('schedule')


async def auto_update_subs_job(context: ContextTypes.DEFAULT_TYPE):
    """Scheduled subscription refresh; off unless auto_sub_update_hours > 0."""
    if 'subs' in _ACTIVE_JOB_TYPES: return
    _ACTIVE_JOB_TYPES.add('subs')
    try:
        from tunnel_logic import tunnel_manager
        def _load():
            with db.get_connection() as (conn, cur):
                cur.execute("SELECT * FROM tunnel_configs WHERE type='sub_source' ORDER BY owner_id,id")
                return cur.fetchall()
        sources = await asyncio.get_running_loop().run_in_executor(EXECUTOR, _load)
        st_all = await _settings_snapshot()
        now = datetime.now()
        for sub in sources:
            uid = sub['owner_id']
            allowed, _ = await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.check_access, uid)
            if not allowed: continue
            monitor=await run_sync(tunnel_manager._get_active_monitor,uid)
            if not monitor:continue
            st = st_all.get(uid, {})
            try: interval = int(st.get('auto_sub_update_hours', '0'))
            except ValueError: continue
            if interval <= 0 or (now - _datetime_setting(st, f'last_sub_{sub["id"]}')).total_seconds() < interval*3600:
                continue
            await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.set_setting, uid, f'last_sub_{sub["id"]}', now.isoformat())
            try:
                await tunnel_manager.process_sub_async(uid, sub, monitor)
            except Exception:
                logger.exception('Auto sub update failed for %s', sub['id'])
    except Exception:
        logger.exception('Auto subscription job failed')
    finally:
        _ACTIVE_JOB_TYPES.discard('subs')

async def check_expiry_job(context: ContextTypes.DEFAULT_TYPE):
    """بررسی سررسید سرویس‌ها"""
    try:
        loop = asyncio.get_running_loop()
        near_expiry = await loop.run_in_executor(EXECUTOR, db.get_near_expiry_services)
        
        by_owner = {}
        for server in near_expiry:
            by_owner.setdefault(server['owner_id'], []).append(server)
        for owner, servers in by_owner.items():
            msg = '⏳ سرویس‌های در حال انقضا (۳ روز مانده):\n'
            msg += '\n'.join(f'🔸 {s["name"]} - {s["ip"]}' for s in servers)
            await send_notification(context, owner, msg, 'expiry', db=db)
            
    except Exception as e:
        logger.error(f"Expiry Job Error: {e}")

async def check_bonus_expiry_job(context: ContextTypes.DEFAULT_TYPE):
    """Expire bonus capacity exactly once in a locked database transaction."""
    def _expire():
        with db.get_connection() as (conn, cur):
            now = get_tehran_datetime().strftime('%Y-%m-%d %H:%M:%S')
            cur.execute('SELECT id,user_id,bonus_limit FROM temp_bonuses WHERE expires_at <= %s FOR UPDATE', (now,))
            bonuses = cur.fetchall()
            for b in bonuses:
                cur.execute('UPDATE users SET server_limit=GREATEST(0,server_limit-%s) WHERE user_id=%s',
                            (b['bonus_limit'], b['user_id']))
                cur.execute('DELETE FROM temp_bonuses WHERE id=%s', (b['id'],))
            conn.commit()
            return len(bonuses)
    try:
        total = await asyncio.get_running_loop().run_in_executor(EXECUTOR, _expire)
        if total: logger.info('Expired %s bonuses', total)
    except Exception:
        logger.exception('Bonus expiry job failed')

async def auto_backup_send_job(context: ContextTypes.DEFAULT_TYPE):
    """Create one private dump, retry transient delivery failures, always clean up."""
    if not SUPER_ADMIN_ID or 'backup' in _ACTIVE_JOB_TYPES:
        return
    from tempfile import TemporaryDirectory
    from telegram.error import BadRequest, NetworkError, RetryAfter

    _ACTIVE_JOB_TYPES.add('backup')
    stage = 'dump'
    try:
        # A private directory also protects the dump if pg_dump creates the file.
        with TemporaryDirectory(prefix='sonar_auto_backup_') as directory:
            filename = 'sonar_auto_backup_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.dump'
            backup_path = os.path.join(directory, filename)
            env = os.environ.copy()
            env['PGPASSWORD'] = str(DB_CONFIG.get('password', ''))
            env['PGCONNECT_TIMEOUT'] = '10'
            cmd = [
                'pg_dump', '--no-password',
                '-h', str(DB_CONFIG.get('host', 'localhost')),
                '-p', str(DB_CONFIG.get('port', '5432')),
                '-U', str(DB_CONFIG.get('user', 'postgres')),
                '-F', 'c', '-f', backup_path,
                str(DB_CONFIG.get('dbname', 'postgres')),
            ]
            # An asynchronous subprocess can be killed and reaped on cancellation,
            # before the temporary directory is removed.
            process = await asyncio.create_subprocess_exec(
                *cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                code = await asyncio.wait_for(process.wait(), timeout=180)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.wait()
                raise
            if code != 0 or not os.path.isfile(backup_path) or os.path.getsize(backup_path) == 0:
                raise RuntimeError('PG_DUMP_FAILED')

            stage = 'telegram'
            caption = f"📦 Auto Backup (PostgreSQL)\n📅 {get_jalali_str()}"
            for attempt in range(3):
                try:
                    # Reopen at byte zero, including after a partially sent request.
                    with open(backup_path, 'rb') as document:
                        await context.bot.send_document(
                            chat_id=SUPER_ADMIN_ID, document=document, caption=caption,
                            filename=filename, connect_timeout=15, write_timeout=120,
                            read_timeout=60, pool_timeout=15)
                    logger.info('Automatic PostgreSQL backup delivered')
                    return True
                except BadRequest:
                    # Invalid chat/document etc. cannot be repaired by network retries.
                    raise
                except RetryAfter as exc:
                    seconds = exc.retry_after
                    if hasattr(seconds, 'total_seconds'):
                        seconds = seconds.total_seconds()
                    delay = max(1.0, float(seconds))
                    if attempt == 2 or delay > 120:
                        raise
                except (NetworkError, asyncio.TimeoutError):
                    if attempt == 2:
                        raise
                    delay = (2, 5)[attempt]
                logger.warning('Automatic backup delivery will retry (attempt=%d/3)', attempt + 2)
                await asyncio.sleep(delay)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # Only types and stages: raw transport exceptions can contain a bot URL.
        cause = type(exc.__cause__).__name__ if exc.__cause__ is not None else 'none'
        logger.error('Automatic backup failed stage=%s type=%s cause=%s', stage, type(exc).__name__, cause)
        return False
    finally:
        _ACTIVE_JOB_TYPES.discard('backup')

# ==============================================================================
# 🚀 STARTUP TASKS (LIGHTWEIGHT)
# ==============================================================================

async def startup_whitelist_job(context: ContextTypes.DEFAULT_TYPE):
    """
    ❌ نسخه قبلی: تلاش برای SSH به همه سرورها (باعث کندی می‌شد)
    ✅ نسخه فعلی: غیرفعال شده تا ربات سریع بالا بیاید.
    """
    logger.info("⏩ Startup Whitelist Job skipped for performance.")
    pass 

async def silent_update_monitor_agent():
    """
    ❌ نسخه قبلی: تلاش برای نصب ایجنت روی همه سرورها (باعث گیر کردن می‌شد)
    ✅ نسخه فعلی: غیرفعال. نصب باید دستی یا از منوی ادمین انجام شود.
    """
    logger.info("⏩ Silent Agent Update skipped for performance.")
    pass

async def send_startup_topic_test(context: ContextTypes.DEFAULT_TYPE):
    """تست ارسال پیام در تاپیک‌ها (اختیاری)"""
    pass

async def system_startup_notification(context: ContextTypes.DEFAULT_TYPE):
    """اعلان روشن شدن ربات به ادمین"""
    global IS_SYSTEM_INITIALIZED
    IS_SYSTEM_INITIALIZED = True
    
    if not SUPER_ADMIN_ID: return
    
    try:
        txt = (
            f"🤖 **ربات سونار رادار (Ultra Pro) آنلاین شد!**\n"
            f"📅 زمان: `{get_jalali_str()}`\n"
            f"✅ وضعیت: **Ready**"
        )
        await context.bot.send_message(chat_id=SUPER_ADMIN_ID, text=txt, parse_mode='Markdown')
    except Exception as e:
        logger.error(f"Startup Notification Error: {e}")

# ==============================================================================
# 🔔 UTILS
# ==============================================================================

async def alert_admin(context, text):
    """ارسال پیام به ادمین اصلی"""
    if not SUPER_ADMIN_ID: return
    try:
        await context.bot.send_message(chat_id=SUPER_ADMIN_ID, text=text, parse_mode='Markdown')
    except Exception: pass

async def _send_server_report(context, uid, values, now):
    from report_delivery import fresh_status,checkhost_summary
    try:
        interval=int(values.get('report_interval','0'))
    except (ValueError,TypeError):
        return
    if interval>1440 and interval%60==0:
        interval//=60
    previous=_datetime_setting(values,'last_server_report_at')
    if previous.tzinfo is not None:
        previous=previous.astimezone(get_tehran_datetime().tzinfo).replace(tzinfo=None)
    if interval<=0 or (now-previous).total_seconds()<interval*60:
        return
    allowed,_=await run_sync(db.check_access,uid,SUPER_ADMIN_ID)
    if not allowed:
        return
    rows=await run_sync(db.get_all_user_servers,uid)
    active=[s for s in rows if s.get('is_active')]
    if not active:
        return
    observed_at=dt.datetime.now(dt.timezone.utc)
    samples={}
    if any(row.get('id') for row in active):
        records=await run_sync(db.execute,
            'SELECT server_id,measured,loss,results FROM sonar_icmp_policy WHERE owner_id=%s AND server_id=ANY(%s)',
            (uid,[r['id'] for r in active]),'all')
        samples={r['server_id']:r for r in records}
    states=[(row,fresh_status(row,observed_at)) for row in active]
    online=[row for row,state in states if state=='Online']
    offline=sum(state=='Offline' for _,state in states)
    unknown=len(active)-len(online)-offline
    lines=['📊 گزارش دوره‌ای زیرساخت',f'🗓 {get_jalali_str()}',
           f'کل: {len(active)} | 🟢 متصل: {len(online)} | ❌ قطع: {offline} | ⚪ نامشخص: {unknown}',
           'منبع: آخرین نمونه مانیتورینگ داخلی (حداکثر ۵ دقیقه)؛ Check-Host فقط برای سرورهای دارای پایش دوره‌ای فعال است. پاسخ/کل | کمترین / میانگین / بیشترین تأخیر (ms). بی‌پاسخی پینگ به‌تنهایی نشانه قطعی نیست.','']
    def pct(value):
        try:
            n=float(value)
            return f'{n:.1f}%' if 0<=n<=100 else '—'
        except (ValueError,TypeError):
            return '—'
    def load(row):
        try:
            cpu,ram=float(row.get('last_cpu')),float(row.get('last_ram'))
            return (cpu+ram)/2 if 0<=cpu<=100 and 0<=ram<=100 else None
        except (ValueError,TypeError):
            return None
    ranked=[(load(row),row) for row in online]
    ranked=[(score,row) for score,row in ranked if score is not None]
    if ranked:
        score,row=min(ranked,key=lambda pair:pair[0])
        lines.extend([f"🏆 کم‌مصرف‌ترین نمونه: {str(row.get('name') or '')[:80]} | CPU/RAM: {score:.1f}%",
                      'معیار سرعت یا کیفیت IP نیست.',''])
    for row,state in states:
        icon,label={'Online':('🟢','متصل'),'Offline':('❌','قطع'),'Unknown':('⚪','نامشخص')}[state]
        agent=str(row.get('last_agent_status') or '').strip().lower() if state!='Unknown' else 'unknown'
        agent_label={'online':'فعال','offline':'غیرفعال'}.get(agent,'نامشخص')
        cpu,ram=(pct(row.get('last_cpu')),pct(row.get('last_ram'))) if state=='Online' else ('—','—')
        lines.extend([f"{icon} {str(row.get('name') or 'بدون نام')[:80]} · {label}",
                      f'   CPU: {cpu} | RAM: {ram} | Agent: {agent_label}',
                      '   Check-Host: '+checkhost_summary(samples.get(row.get('id')),observed_at),''])
    if await send_notification(context,uid,'\n'.join(lines),'report',parse_mode=None,db=db):
        await run_sync(db.set_setting,uid,'last_server_report_at',now.isoformat())
        logger.info('Periodic server report delivered')
    else:
        logger.warning('Periodic server report delivery incomplete; timestamp unchanged')


async def server_report_job(context):
    if 'server-report' in _ACTIVE_JOB_TYPES:
        return
    _ACTIVE_JOB_TYPES.add('server-report')
    try:
        settings=await _settings_snapshot()
        now=get_tehran_datetime().replace(tzinfo=None)
        for uid,values in settings.items():
            try:
                await _send_server_report(context,uid,values,now)
            except Exception as exc:
                logger.warning('Server report owner failed: %s',type(exc).__name__)
    except Exception as exc:
        logger.error('Server report job failed: %s',type(exc).__name__)
    finally:
        _ACTIVE_JOB_TYPES.discard('server-report')


def _heartbeat_candidates(database):
    # Rotate through eligible registered agents even when a subscription is
    # unavailable or the monitor cannot establish a definite result.
    with database.get_connection() as (conn,cur):
        cur.execute("""INSERT INTO pro_job_cursors(name,last_id,updated_at) VALUES('quick_heartbeat',0,'-infinity')
            ON CONFLICT DO NOTHING""")
        cur.execute("UPDATE pro_job_cursors SET updated_at=clock_timestamp() WHERE name='quick_heartbeat' AND updated_at<=clock_timestamp()-INTERVAL '8 seconds' RETURNING last_id")
        cursor=cur.fetchone()
        if not cursor:
            conn.commit()
            return []
        pos=cursor['last_id']
        cur.execute("""SELECT s.id,s.owner_id,s.ip,s.port,s.ws_port,s.agent_id,
                a.xmin::text AS enrollment,clock_timestamp() AS started,
                COUNT(*) OVER () AS fleet_size
            FROM servers s JOIN agent_nodes a ON a.id=s.agent_id AND a.ip=s.ip
                AND a.ssh_port=s.port AND a.ws_port=s.ws_port
            WHERE s.is_active=1 AND a.agent_cert_pem<>'' AND a.agent_token<>''
                AND s.port BETWEEN 1 AND 65535 AND s.ws_port BETWEEN 1 AND 65535
                AND sonar_monitor_allowed(s.owner_id,'servers',s.id)
                AND NOT EXISTS (SELECT 1 FROM sonar_server_sample_leases l
                    WHERE l.server_id=s.id AND l.expires_at>clock_timestamp())
                AND sonar_monitor_allowed(s.owner_id,'agents',s.id)
            ORDER BY (s.id>%s) DESC,s.id LIMIT 16""",(pos,))
        rows=cur.fetchall()
        if rows:
            cur.execute("UPDATE pro_job_cursors SET last_id=%s WHERE name='quick_heartbeat'",(rows[-1]['id'],))
        conn.commit()
        return rows


async def _heartbeat_signal(row,slots=None):
    """Only concurrent loss of both registered paths can count toward outage."""
    import ipaddress
    import errno
    row.pop('ssh_reachable',None)
    row.pop('resources',None)
    row.pop('timing',None)
    address=ipaddress.ip_address(row['ip'])
    if not address.is_global or address.is_multicast or address.is_reserved:
        return None
    try:
        result=await asyncio.wait_for(ServerMonitor.ws_send_command(
            str(address),row['ws_port'],None,{'action':'get_stats'},timeout=2,lookup_slots=slots),7)
    except asyncio.TimeoutError:
        # The overall deadline includes queueing for local credentials.
        return None
    if not isinstance(result,dict):
        return None
    if result.get('status')=='Online' and not result.get('error'):
        row['timing']=result.get('_local_timing',{})
        row['resources']={k:result[k] for k in ('cpu','ram','disk')
                          if type(result.get(k)) in (int,float) and 0<=result[k]<=100}
        return True
    error=str(result.get('error',''))
    if error!='timeout' and not error.startswith('os_error:'):
        return None
    try:
        _,writer=await asyncio.wait_for(asyncio.open_connection(str(address),row['port']),2)
    except asyncio.TimeoutError:
        return False
    except OSError as exc:
        return False if exc.errno in (errno.ETIMEDOUT,errno.ECONNREFUSED,errno.EHOSTUNREACH) else None
    writer.close()
    row['ssh_reachable']=True
    # An open SSH socket alone cannot confirm recovery.
    return None


def _store_heartbeat(database,row,signal):
    from pro_store import ProStore
    from settings import DOWN_RETRY_LIMIT
    store=ProStore(database)
    sid,owner=row['id'],row['owner_id']
    with database.get_connection() as (conn,cur):
        # One round takes ceil(eligible / 16) ten-second ticks. Allow
        # scheduling jitter but never bridge a long monitoring interruption.
        rounds=(row.get('fleet_size',1)+15)//16
        agent_window=max(45,min(300,10*rounds+15))
        cur.execute("""SELECT s.name,s.resource_thresholds,s.path_quality,
                s.quick_agent_ref=s.agent_id AND s.quick_agent_at>NOW()-%s*INTERVAL '1 second' AS recent_quality,
                (s.maintenance_until IS NULL OR s.maintenance_until<=NOW()) AS resources_enabled,
                (s.maintenance_until IS NULL OR s.maintenance_until<=NOW())
                AND COALESCE((SELECT value FROM settings WHERE owner_id=s.owner_id
                AND key='down_alert_enabled'),'1')='1' AS notify
            FROM servers s JOIN agent_nodes a ON a.id=s.agent_id AND a.ip=s.ip
                AND a.ssh_port=s.port AND a.ws_port=s.ws_port
            WHERE s.id=%s AND s.owner_id=%s AND s.agent_id=%s AND a.xmin::text=%s
                AND s.is_active=1 AND clock_timestamp()-%s::timestamptz<INTERVAL '10 seconds'
                AND sonar_monitor_allowed(s.owner_id,'servers',s.id)
                AND sonar_monitor_allowed(s.owner_id,'agents',s.id) FOR UPDATE OF s""",
                (max(90,agent_window),sid,owner,row['agent_id'],row['enrollment'],row['started']))
        server=cur.fetchone()
        if not server:
            conn.commit()
            return
        cur.execute("""SELECT 1 FROM sonar_server_sample_leases WHERE server_id=%s
            AND expires_at>clock_timestamp() UNION ALL
            SELECT 1 FROM pro_server_monitor_state WHERE server_id=%s
            AND owner_id=%s AND last_checked_at>=%s::timestamptz-INTERVAL '2 seconds'""",
            (sid,sid,owner,row['started']))
        if cur.fetchone():
            conn.commit()
            return
        # An open port alone does not establish host recovery. Record only
        # the Agent path and keep any confirmed host outage open.
        if signal is None and not row.get('ssh_reachable'):
            conn.commit()
            return
        cur.execute("""UPDATE servers SET quick_agent_at=%s,quick_agent_ref=agent_id,
            quick_agent_failures=CASE WHEN %s THEN 0
                WHEN quick_agent_ref=agent_id AND quick_agent_at>NOW()-%s*INTERVAL '1 second'
                THEN LEAST(3,quick_agent_failures+1) ELSE 1 END
            WHERE id=%s AND (quick_agent_at IS NULL OR quick_agent_at<%s-INTERVAL '2 seconds')
            RETURNING quick_agent_failures""",(row['started'],signal is not None,agent_window,sid,row['started']))
        updated=cur.fetchone()
        if not updated:
            conn.commit()
            return
        store.record_path_quality(cur,owner,sid,server,signal,row.get('timing',{}))
        if signal is True or (signal is None and updated['quick_agent_failures']==3):
            store.record_agent_path(cur,owner,sid,server['name'],signal is True,server['notify'])
        if signal is True and row.get('resources') and server['resources_enabled']:
            cur.execute("""UPDATE servers SET quick_resource_at=NOW()
                WHERE id=%s AND COALESCE(GREATEST(quick_resource_at,last_checked_at),
                    '-infinity'::timestamptz)<NOW()-INTERVAL '18 seconds'""",(sid,))
            if cur.rowcount:
                store.record_resource_alerts(cur,owner,sid,server['name'],row['resources'],server['resource_thresholds'])
        if signal is None:
            cur.execute("""UPDATE pro_server_monitor_state SET consecutive_failures=0
                WHERE owner_id=%s AND server_id=%s AND last_status<>'down'""",(owner,sid))
            conn.commit()
            return
        event,_,generation=store.record_server_transition(cur,owner,sid,signal,DOWN_RETRY_LIMIT,
            server['name'],'ارتباط با Agent و پورت SSH از مسیر پایش برقرار نشد.',server['notify'])
        if event:
            cur.execute("UPDATE servers SET last_status=%s WHERE id=%s",('Online' if signal else 'Offline',sid))
        conn.commit()
    if event:
        store.publish_server_transition(event,owner,sid,server['name'],generation)


async def quick_heartbeat_job(context, database=None):
    """Bounded reachability checks; never issue SSH commands or write telemetry."""
    database = db if database is None else database
    # Leave pool capacity for the panel and other monitoring jobs.
    capacity=getattr(getattr(database,'pool',None),'maxconn',2)
    slots=asyncio.Semaphore(max(1,min(4,capacity//2)))
    async def database_call(fn,*args):
        async with slots:
            return await run_sync(fn,*args)

    async def inspect_one(row):
        try:
            if row['id'] in _RESOURCE_RUNNING:return
            allowed,_=await database_call(database.check_access,row['owner_id'],SUPER_ADMIN_ID)
            if not allowed:return
            signal=await _heartbeat_signal(row,slots)
            if signal is not None or row.get('ssh_reachable'):
                await database_call(_store_heartbeat,database,row,signal)
        except Exception as exc:
            logger.warning('Heartbeat unavailable server=%s type=%s',row['id'],type(exc).__name__)
    rows=await run_sync(_heartbeat_candidates,database)
    await asyncio.gather(*(inspect_one(row) for row in rows))
