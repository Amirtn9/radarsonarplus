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

CPU_ALERT_TRACKER = {}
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
        if not await run_sync(claim_sample,db,sid):return
        async with _RESOURCE_LIMIT:
            stats=await StatsManager.check_full_stats(srv['ip'],srv['port'],srv['username'],sec.decrypt(srv.get('password') or ''),ws_port=srv.get('ws_port'))
        if not await run_sync(db.persist_server_observation,srv,stats):
            return
        maintenance=srv.get('maintenance_until')
        if maintenance and maintenance>datetime.now(maintenance.tzinfo):return
        if stats.get('status')!='Online':
            return
        settings=(await _settings_snapshot()).get(owner,{})
        exceeded=[]
        for name,default in (('cpu',80),('ram',80),('disk',90)):
            value=stats.get(name)
            try:limit=max(0,min(100,float(settings.get(name+'_threshold',default))))
            except (ValueError,TypeError):limit=default
            if value is not None and float(value)>=limit:
                exceeded.append(f'{name.upper()}: {float(value):.1f}% | حد: {limit:g}%')
        if exceeded:
            now=time.monotonic()
            if now-CPU_ALERT_TRACKER.get(sid,-1000)>=max(60,min(86400,int(settings.get('resource_cooldown_seconds',600)))):
                sent=await send_notification(context,owner,'⚠️ مصرف منابع '+srv['name']+'\n'+'\n'.join(exceeded),'resource',db=db)
                if sent:CPU_ALERT_TRACKER[sid]=now
        else:
            CPU_ALERT_TRACKER.pop(sid,None)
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
            monitor=await run_sync(tunnel_manager._get_active_monitor,uid)
            if not monitor:continue
            st = settings.get(uid, {})
            try: interval = int(st.get('config_report_interval', '0'))
            except ValueError: continue
            if interval <= 0 or (now - _datetime_setting(st, 'last_config_report_at')).total_seconds() < interval * 60:
                continue
            # Save the timestamp *before* starting, preventing duplicate overlapping jobs.
            await asyncio.get_running_loop().run_in_executor(EXECUTOR, db.set_setting, uid, 'last_config_report_at', now.isoformat())
            try:
                def size_setting(key,default):
                    try:return max(0.0,min(10.0,float(st.get(key,default))))
                    except (ValueError,TypeError):return default
                try:big_interval=max(10,int(st.get('monitor_big_interval','60')))
                except ValueError:big_interval=60
                heavy=(now-_datetime_setting(st,'last_big_test_at')).total_seconds()>=big_interval*60
                size=size_setting('monitor_big_size',10.0) if heavy else size_setting('monitor_small_size',0.5)
                if heavy:await run_sync(db.set_setting,uid,'last_big_test_at',now.isoformat())
                _, healthy, failed = await tunnel_manager.process_singles_async(configs, monitor, uid=uid,size=size)
                unknown = len(configs) - healthy - failed
                report = f'📡 گزارش دوره‌ای: {healthy} سالم، {failed} ناموفق، {unknown} نامشخص از {len(configs)} کانفیگ'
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
                if not delivered:
                    logger.warning('Scheduled config report undelivered user=%s',uid)
            except Exception:
                logger.exception('Config monitoring failed for %s', uid)
    finally:
        _ACTIVE_JOB_TYPES.discard('monitor')


def _scheduled_items_snapshot():
    with db.get_connection() as (conn, cur):
        cur.execute("SELECT * FROM tunnel_configs WHERE monitoring_enabled=TRUE AND sonar_monitor_allowed(owner_id,'configs',id) AND type IN ('single','json') ORDER BY owner_id,id")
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

async def server_report_job(context):
    if 'server-report' in _ACTIVE_JOB_TYPES:return
    _ACTIVE_JOB_TYPES.add('server-report')
    try:
        settings=await _settings_snapshot()
        now=get_tehran_datetime().replace(tzinfo=None)
        for uid,values in settings.items():
            try:interval=int(values.get('report_interval','0'))
            except (ValueError,TypeError):continue
            # Values above the UI's maximum are legacy seconds, never legal new minutes.
            if interval>1440 and interval%60==0:interval//=60
            if interval<=0 or (now-_datetime_setting(values,'last_server_report_at')).total_seconds()<interval*60:continue
            allowed,_=await run_sync(db.check_access,uid,SUPER_ADMIN_ID)
            if not allowed:continue
            rows=await run_sync(db.get_all_user_servers,uid)
            active=[s for s in rows if s.get('is_active')]
            if not active:continue
            # Report separates host reachability from Agent health. Unknown values
            # remain unknown; never turn a failed/missing metric into a fake zero.
            def pct(value):
                try:
                    number=float(value)
                    return f'{number:.1f}%' if 0 <= number <= 100 else '—'
                except (TypeError,ValueError):
                    return '—'
            def state(value):
                return str(value or 'Unknown').strip().lower()
            online_rows=[r for r in active if state(r.get('last_status'))=='online']
            offline_rows=[r for r in active if state(r.get('last_status'))!='online']
            text=('📊 <b>گزارش دوره‌ای زیرساخت</b>\n'
                  f'🗓 {get_jalali_str()}\n'
                  f'━━━━━━━━━━━━━━━━━━\n'
                  f'🖥 کل سرورها: {len(active)}  |  🟢 متصل: {len(online_rows)}  |  ❌ قطع: {len(offline_rows)}\n\n')
            # Ranking is based only on the latest persisted CPU/RAM sample.
            def load(row):
                try:
                    cpu,ram=float(row.get('last_cpu')),float(row.get('last_ram'))
                    if not (0 <= cpu <= 100 and 0 <= ram <= 100): return None
                    return (cpu+ram)/2
                except (TypeError,ValueError):
                    return None
            candidates=[(load(row),row) for row in online_rows]
            candidates=[(score,row) for score,row in candidates if score is not None]
            if candidates:
                least=min(candidates,key=lambda x:x[0])
                text+=(f'🏆 <b>کم‌مصرف‌ترین سرور ثبت‌شده</b>\n'
                       f'{html.escape(str(least[1]["name"]))} · میانگین CPU/RAM: <b>{least[0]:.1f}%</b>\n'
                       'ℹ️ رتبه‌بندی بر اساس آخرین نمونه ذخیره‌شده است؛ معیار سرعت زنده نیست.\n\n')
            text+='<b>وضعیت سرورها</b>\n'
            for row in active:
                host_up=state(row.get('last_status'))=='online'
                agent_up=state(row.get('last_agent_status'))=='online'
                icon='🟢' if host_up else '❌'
                host_label='متصل' if host_up else 'قطع'
                agent_label='فعال' if agent_up else 'غیرفعال'
                cpu,ram=pct(row.get('last_cpu')),pct(row.get('last_ram'))
                text+=(f'{icon} <b>{html.escape(str(row.get("name") or "بدون نام")[:80])}</b> · {host_label}\n'
                       f'   CPU: {cpu}  |  RAM: {ram}\n'
                       f'   Agent: {"🟢" if agent_up else "❌"} {agent_label}\n')
                if not host_up and row.get('last_error'):
                    text+=f'   علت: {html.escape(str(row["last_error"])[:180])}\n'
                text+='\n'
            if await send_notification(context,uid,text,'report',parse_mode='HTML',db=db):
                await run_sync(db.set_setting,uid,'last_server_report_at',now.isoformat())
    except Exception as exc:
        logger.error('Server report job failed: %s',type(exc).__name__)
    finally:
        _ACTIVE_JOB_TYPES.discard('server-report')
