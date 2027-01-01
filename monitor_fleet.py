"""Opt-in, backward-compatible Iran monitoring pool.

No SSH, TLS or WebSocket transport is replaced. Only enrolled agents may be
selected. Shared non-admin endpoints require the server owner's opt-in and
administrator activation. No unrestricted cross-tenant server listing.
"""
from __future__ import annotations
import hashlib
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Literal

import psycopg2
from psycopg2.pool import PoolError

logger = logging.getLogger(__name__)

POLICIES = ('latency', 'load', 'balanced')


def install_schema(db):
    with db.get_connection() as (conn, cur):
        cur.execute('''CREATE TABLE IF NOT EXISTS monitor_fleet_nodes(
          server_id INTEGER PRIMARY KEY REFERENCES servers(id) ON DELETE CASCADE,
          offered_by BIGINT NOT NULL, approved_by BIGINT,
          enabled BOOLEAN NOT NULL DEFAULT FALSE,
          latency_ms DOUBLE PRECISION,
          cpu_pct DOUBLE PRECISION,
          last_probe_ok BOOLEAN,
          last_probe_at TIMESTAMPTZ,
          error_code TEXT,
          changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )''')
        cur.execute('ALTER TABLE monitor_fleet_nodes ADD COLUMN IF NOT EXISTS admin_only BOOLEAN NOT NULL DEFAULT FALSE')
        cur.execute('ALTER TABLE monitor_fleet_nodes ADD COLUMN IF NOT EXISTS relay_ready BOOLEAN NOT NULL DEFAULT FALSE')
        # Global SSH relay pool: explicit operator priority is stable; live score breaks ties.
        cur.execute('ALTER TABLE monitor_fleet_nodes ADD COLUMN IF NOT EXISTS route_priority INTEGER NOT NULL DEFAULT 100')
        cur.execute('ALTER TABLE monitor_fleet_nodes ADD COLUMN IF NOT EXISTS last_relay_success_at TIMESTAMPTZ')
        cur.execute('ALTER TABLE monitor_fleet_nodes ADD COLUMN IF NOT EXISTS relay_failure_until TIMESTAMPTZ')
        # Optional operational metrics; existing nodes and identities are retained.
        for column, definition in (
            ('inflight', 'INTEGER NOT NULL DEFAULT 0'),
            ('completed_tests', 'BIGINT NOT NULL DEFAULT 0'),
            ('successful_tests', 'BIGINT NOT NULL DEFAULT 0'),
            ('consecutive_failures', 'INTEGER NOT NULL DEFAULT 0'),
            ('last_test_at', 'TIMESTAMPTZ')):
            cur.execute(f'ALTER TABLE monitor_fleet_nodes ADD COLUMN IF NOT EXISTS {column} {definition}')
        # Expiring leases prevent crashed workers from blocking capacity forever.
        cur.execute("CREATE TABLE IF NOT EXISTS monitor_fleet_test_leases (lease_id TEXT PRIMARY KEY, server_id INTEGER NOT NULL REFERENCES monitor_fleet_nodes(server_id) ON DELETE CASCADE, expires_at TIMESTAMPTZ NOT NULL)")
        cur.execute("CREATE INDEX IF NOT EXISTS monitor_fleet_active_leases ON monitor_fleet_test_leases(server_id,expires_at)")
        cur.execute("""CREATE TABLE IF NOT EXISTS monitor_relay_affinity(
          target_key TEXT PRIMARY KEY,
          server_id INTEGER NOT NULL REFERENCES monitor_fleet_nodes(server_id) ON DELETE CASCADE,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
        cur.execute("DELETE FROM monitor_relay_affinity WHERE updated_at<NOW()-INTERVAL '7 days'")
        cur.execute('''CREATE TABLE IF NOT EXISTS monitor_fleet_policy(
          id SMALLINT PRIMARY KEY CHECK(id=1),
          strategy TEXT NOT NULL DEFAULT 'balanced' CHECK(strategy IN ('latency','load','balanced'))
        )''')
        cur.execute("INSERT INTO monitor_fleet_policy(id,strategy) VALUES(1,'balanced') ON CONFLICT DO NOTHING")
        cur.execute('ALTER TABLE monitor_fleet_policy ADD COLUMN IF NOT EXISTS last_server_id INTEGER NOT NULL DEFAULT 0')
        conn.commit()


def policy(db):
    row = db.execute('SELECT strategy FROM monitor_fleet_policy WHERE id=1',fetch='one')
    return row['strategy'] if row and row['strategy'] in POLICIES else 'balanced'


# Common inventory/selection fields. Consent, ownership and endpoint identity
# are evaluated in the same query; never infer opt-in from admin_only alone.
_POOL_COLUMNS="""s.id,s.name,s.ip,s.ws_port,s.owner_id,s.location_type,
        s.last_cpu,s.last_agent_status,s.last_checked_at,f.enabled,f.approved_by,f.offered_by,
        f.latency_ms,f.cpu_pct,f.last_probe_ok,f.last_probe_at,f.error_code,
        (SELECT COUNT(*) FROM monitor_fleet_test_leases l WHERE l.server_id=f.server_id AND l.expires_at>NOW()) AS inflight,
        f.completed_tests,f.successful_tests,f.consecutive_failures,f.admin_only,f.relay_ready,f.route_priority,
        COALESCE(a.agent_cert_pem,'')<>'' AS tls_enrolled,
        COALESCE(a.agent_token,'')<>'' AS token_configured"""
_POOL_FROM=""" FROM monitor_fleet_nodes f JOIN servers s ON s.id=f.server_id
      LEFT JOIN agent_nodes a ON a.id=s.agent_id AND a.ip=s.ip AND a.ssh_port=s.port AND a.ws_port=s.ws_port
      WHERE s.is_active=1 AND sonar_monitor_allowed(s.owner_id,'agents',s.id)
      AND s.location_type IN ('ir','ext')"""
# A main-admin approval is mandatory; someone else's row must still carry
# the current owner's explicit offer, even when the caller is the admin.
_SHARED_CONDITION="""f.enabled=TRUE AND f.approved_by=%s
      AND (s.owner_id=%s OR (f.offered_by=s.owner_id AND f.admin_only=FALSE))"""
_PROBE_CONDITION="""f.enabled=TRUE AND f.approved_by=%s
      AND (s.owner_id=%s OR s.owner_id=%s OR (f.offered_by=s.owner_id AND f.admin_only=FALSE))"""
_RUNNABLE_CONDITION=""" AND a.agent_cert_pem<>'' AND a.agent_token<>''
      AND f.last_probe_ok=TRUE AND f.last_probe_at>NOW()-INTERVAL '5 minutes'"""

def _is_authorized(row, admin_id, owner=None):
    return bool(admin_id and row.get('enabled') is True and row.get('approved_by')==int(admin_id)
                and (row.get('owner_id')==int(admin_id) or (owner is not None and row.get('owner_id')==owner) or
                     (row.get('offered_by')==row.get('owner_id') and row.get('admin_only') is False
                      and row.get('owner_id') is not None)))

def _is_runnable(row, admin_id, strategy, owner=None):
    return (_is_authorized(row,admin_id,owner) and row.get('tls_enrolled') is True
            and row.get('token_configured') is True and score(row,strategy)!=math.inf)

def available_workspace_nodes(db, admin_id, user_id=None):
    """Own and admin inventory may show pending rows; other tenants only approved offers."""
    uid=int(user_id if user_id is not None else admin_id)
    owner=int(db.workspace_owner(uid))
    query='SELECT '+_POOL_COLUMNS+_POOL_FROM
    if uid==int(admin_id):
        rows=db.execute(query+' ORDER BY f.route_priority,s.id',fetch='all')
    else:
        rows=db.execute(query+' AND (s.owner_id=%s OR ('+_SHARED_CONDITION+')) ORDER BY f.route_priority,s.id',
                        (owner,int(admin_id),int(admin_id)),fetch='all')
    return [dict(r) for r in (rows or []) if uid==int(admin_id) or r['owner_id']==owner or _is_authorized(r,admin_id)]

def admin_fleet_inventory(db, admin_id):
    """Admin management inventory, including unapproved enrolled nodes.

    This is not a selection or access grant; activation still checks TLS,
    ownership or an existing explicit owner offer in the approval transaction.
    """
    if not admin_id:return []
    rows=db.execute("""SELECT """+_POOL_COLUMNS+""",
        (s.owner_id=%s) AS owned_by_admin,
        COALESCE(f.offered_by=s.owner_id AND f.admin_only=FALSE,FALSE) AS owner_opted_in
        FROM servers s LEFT JOIN monitor_fleet_nodes f ON f.server_id=s.id
        LEFT JOIN agent_nodes a ON a.id=s.agent_id AND a.ip=s.ip AND a.ssh_port=s.port AND a.ws_port=s.ws_port
        WHERE s.is_active=1 AND s.location_type IN ('ir','ext')
        ORDER BY COALESCE(f.route_priority,100),s.id""",(int(admin_id),),fetch='all')
    items=[]
    for row in rows or []:
        item=dict(row)
        item['activation_allowed']=bool((item['owned_by_admin'] or item['owner_opted_in'])
            and item.get('tls_enrolled') and item.get('token_configured'))
        items.append(item)
    return items


def available(db, admin_id, user_id=None):
    """Iran-only inventory; callers selecting a probe must use runnable selectors."""
    return [r for r in available_workspace_nodes(db,admin_id,user_id) if r.get('location_type')=='ir']

def available_probe_nodes(db, admin_id, user_id=None):
    """Only consent-bound, TLS-enrolled and freshly healthy nodes are runnable."""
    if not admin_id:return []
    strategy=policy(db)
    owner=int(db.workspace_owner(int(user_id if user_id is not None else admin_id)))
    return sorted((r for r in available_workspace_nodes(db,admin_id,user_id)
                   if _is_runnable(r,admin_id,strategy,owner)),
        key=lambda r:(int(r['route_priority'] if r.get('route_priority') is not None else 100),
                      score(r,strategy),int(r['id'])))

def probe_node_label(user_id, node, admin_id):
    owner=int(node.get('owner_id') or user_id)
    if int(user_id)!=int(admin_id) and owner!=int(user_id):
        label='platform' if owner==int(admin_id) else 'shared'
    else:
        label=node.get('name') or node['id']
    return f"{node.get('location_type') or 'unknown'}:{label}:{node['id']}"[:80]

def probe_node_display(user_id,node,admin_id):
    """Customer-facing name only; no fallback to infrastructure IP."""
    if int(user_id)==int(admin_id) or node.get('owner_id')==int(user_id):
        return str(node.get('name') or 'Agent')[:100]
    return 'Agent مشترک تأییدشده'

def probe_endpoint_allowed(db,admin_id,uid,ip,port):
    """Revalidate immediately before sending customer configuration data."""
    if not admin_id:return False
    owner=int(db.workspace_owner(int(uid)))
    row=db.execute('SELECT s.id'+_POOL_FROM+' AND '+_PROBE_CONDITION+_RUNNABLE_CONDITION+
                   ' AND s.ip=%s AND s.ws_port=%s LIMIT 1',
                   (int(admin_id),owner,int(admin_id),str(ip),int(port)),fetch='one')
    return bool(row)

def relay_candidates(db, admin_id):
    """All admin-approved, TLS-enrolled Agent nodes in either region for health probes."""
    if not admin_id:
        return []
    try:
        rows=db.execute('''SELECT s.id,s.name,s.ip,s.port,s.ws_port,s.owner_id,s.location_type,
              f.enabled,f.approved_by,f.offered_by,f.admin_only,f.relay_ready,f.route_priority,
              f.latency_ms,f.cpu_pct,f.last_probe_ok,f.last_probe_at,f.error_code,
              f.completed_tests,f.successful_tests,f.consecutive_failures,
              (SELECT COUNT(*) FROM monitor_fleet_test_leases l
                 WHERE l.server_id=f.server_id AND l.expires_at>NOW()) AS inflight
            FROM servers s JOIN agent_nodes a ON a.id=s.agent_id AND a.ip=s.ip AND a.ssh_port=s.port AND a.ws_port=s.ws_port
            JOIN monitor_fleet_nodes f ON f.server_id=s.id
            WHERE s.is_active=1 AND sonar_monitor_allowed(s.owner_id,'agents',s.id) AND s.location_type IN ('ir','ext')
              AND f.enabled=TRUE AND f.approved_by=%s
              AND a.agent_cert_pem<>'' AND a.agent_token<>''
              AND (s.owner_id=%s OR (f.admin_only=FALSE AND EXISTS(
                    SELECT 1 FROM monitor_fleet_nodes offered WHERE offered.server_id=s.id
                      AND offered.offered_by=s.owner_id AND offered.admin_only=FALSE)))
            ORDER BY f.route_priority,s.id''',(int(admin_id),int(admin_id)),fetch='all')
        return [dict(row) for row in (rows or [])]
    except Exception:
        return []

def available_relay_nodes(db, admin_id, *, user_id=None, exclude_ip=None):
    """All regions, but only explicitly approved, healthy, TLS-enrolled relay Agents.

    Relay uses additional readiness and cooldown checks beyond the probe pool. No credentials or
    certificate contents are returned to callers.
    """
    if not admin_id:
        return []
    try:
        strategy = policy(db)
        rows = db.execute('''SELECT s.id,s.name,s.ip,s.port,s.ws_port,s.owner_id,s.location_type,
              f.enabled,f.approved_by,f.offered_by,f.admin_only,f.relay_ready,f.route_priority,
              f.latency_ms,f.cpu_pct,f.last_probe_ok,f.last_probe_at,f.error_code,
              f.completed_tests,f.successful_tests,f.consecutive_failures,
              (SELECT COUNT(*) FROM monitor_fleet_test_leases l
                 WHERE l.server_id=f.server_id AND l.expires_at>NOW()) AS inflight,
              (a.agent_cert_pem<>'') AS tls_enrolled,(a.agent_token<>'') AS token_configured
            FROM servers s
            JOIN agent_nodes a ON a.id=s.agent_id AND a.ip=s.ip AND a.ssh_port=s.port AND a.ws_port=s.ws_port
            JOIN monitor_fleet_nodes f ON f.server_id=s.id
            WHERE s.is_active=1 AND sonar_monitor_allowed(s.owner_id,'agents',s.id) AND s.location_type IN ('ir','ext')
              AND f.enabled=TRUE AND f.approved_by=%s AND f.relay_ready=TRUE
              AND a.agent_cert_pem<>'' AND a.agent_token<>''
              AND (s.owner_id=%s OR (f.admin_only=FALSE AND EXISTS(
                    SELECT 1 FROM monitor_fleet_nodes offered WHERE offered.server_id=s.id
                      AND offered.offered_by=s.owner_id AND offered.admin_only=FALSE)))
              AND (f.relay_failure_until IS NULL OR f.relay_failure_until<=NOW())
              AND f.last_probe_ok=TRUE AND f.last_probe_at>NOW()-INTERVAL '5 minutes'
            ORDER BY f.route_priority,s.id''', (int(admin_id),int(admin_id)), fetch='all')
    except Exception:
        return []
    items=[]
    for row in rows or []:
        item=dict(row)
        if exclude_ip and str(item.get('ip'))==str(exclude_ip):
            continue
        if not _is_runnable(item,admin_id,strategy) or item.get('relay_ready') is not True:
            continue
        items.append(item)
    # Priority is operator-controlled and stable; score balances nodes at the same priority.
    items.sort(key=lambda item:(int(item['route_priority'] if item.get('route_priority') is not None else 100), score(item,strategy), int(item['id'])))
    return items[:8]


def record_relay_result(db, server_id, success):
    """Update route health/cooldown without storing target credentials or raw errors."""
    if success:
        db.execute('''UPDATE monitor_fleet_nodes SET last_relay_success_at=NOW(),
             relay_failure_until=NULL,consecutive_failures=0 WHERE server_id=%s''',(int(server_id),))
    else:
        db.execute('''UPDATE monitor_fleet_nodes SET consecutive_failures=LEAST(consecutive_failures+1,1000),
             relay_failure_until=CASE WHEN consecutive_failures>=1 THEN NOW()+INTERVAL '3 minutes' ELSE relay_failure_until END
             WHERE server_id=%s''',(int(server_id),))


def get_relay_affinity(db, target_key, ttl_seconds=600):
    row=db.execute('''SELECT server_id FROM monitor_relay_affinity
        WHERE target_key=%s AND updated_at>NOW()-(%s * INTERVAL '1 second')''',
        (str(target_key),max(1,int(ttl_seconds))),fetch='one')
    return int(row['server_id']) if row else None


def set_relay_affinity(db, target_key, server_id):
    db.execute('''INSERT INTO monitor_relay_affinity(target_key,server_id,updated_at)
        VALUES(%s,%s,NOW()) ON CONFLICT(target_key) DO UPDATE SET
        server_id=EXCLUDED.server_id,updated_at=NOW()''',(str(target_key),int(server_id)))


def clear_relay_affinity(db, target_key, server_id=None):
    if server_id is None:
        db.execute('DELETE FROM monitor_relay_affinity WHERE target_key=%s',(str(target_key),))
    else:
        db.execute('DELETE FROM monitor_relay_affinity WHERE target_key=%s AND server_id=%s',(str(target_key),int(server_id)))

def offer(db, uid, server_id, enabled):
    uid=int(uid);server_id=int(server_id)
    with db.get_connection() as (conn,cur):
        cur.execute('SELECT owner_id,location_type FROM servers WHERE id=%s AND owner_id=%s FOR UPDATE', (server_id,uid))
        row=cur.fetchone()
        if not row: raise PermissionError('Server outside workspace')
        if int(row['owner_id'])!=uid: raise PermissionError('Only the workspace owner may share its agent')
        if row['location_type'] not in ('ir','ext'): raise ValueError('Valid server region is required')
        if enabled:
            cur.execute('''INSERT INTO monitor_fleet_nodes(server_id,offered_by,enabled,approved_by)
                           VALUES (%s,%s,FALSE,NULL) ON CONFLICT(server_id) DO UPDATE
                           SET offered_by=EXCLUDED.offered_by,admin_only=FALSE,changed_at=NOW()''',(server_id,uid))
        else:
            cur.execute('DELETE FROM monitor_fleet_nodes WHERE server_id=%s AND offered_by=%s',(server_id,uid))
        conn.commit()


def _approve_in_cursor(cur, admin_id, server_id, enabled):
    if not enabled:
        cur.execute('''SELECT s.id,s.owner_id,f.offered_by FROM servers s
            LEFT JOIN monitor_fleet_nodes f ON f.server_id=s.id
            WHERE s.id=%s AND s.is_active=1 AND s.location_type IN ('ir','ext') FOR UPDATE OF s''',(int(server_id),))
        row=cur.fetchone()
        if not row:raise ValueError('Active server required')
        cur.execute('''UPDATE monitor_fleet_nodes SET enabled=FALSE,approved_by=NULL,relay_ready=FALSE,
            relay_failure_until=NULL,changed_at=NOW() WHERE server_id=%s''',(int(server_id),))
        if getattr(cur,'rowcount',1)==0:raise ValueError('Agent is not currently registered in the relay pool')
        return
    cur.execute('''SELECT s.id,s.owner_id FROM servers s JOIN agent_nodes a ON s.agent_id=a.id
        AND a.ip=s.ip AND a.ssh_port=s.port AND a.ws_port=s.ws_port
        WHERE s.id=%s AND s.is_active=1 AND s.location_type IN ('ir','ext')
          AND a.agent_cert_pem<>'' AND a.agent_token<>'' FOR UPDATE OF s''',(int(server_id),))
    row=cur.fetchone()
    if not row:raise ValueError('Active enrolled Agent required (install/repair TLS first)')
    owner=int(row['owner_id'])
    if owner!=admin_id:
        cur.execute('SELECT 1 FROM monitor_fleet_nodes WHERE server_id=%s AND offered_by=%s AND admin_only=FALSE FOR UPDATE',(int(server_id),owner))
        if not cur.fetchone():
            raise PermissionError('Server owner must explicitly offer this Agent before administrator approval')
    # Admin-owned approved nodes are platform infrastructure; other owners require opt-in.
    admin_only=(owner==admin_id)
    cur.execute('''INSERT INTO monitor_fleet_nodes(server_id,offered_by,enabled,approved_by,admin_only)
          VALUES(%s,%s,TRUE,%s,%s) ON CONFLICT (server_id) DO UPDATE SET
          enabled=TRUE,approved_by=EXCLUDED.approved_by,admin_only=EXCLUDED.admin_only,changed_at=NOW()''',
          (int(server_id),owner,admin_id,admin_only))


def approve_many(db, admin_id, server_ids, enabled):
    """Atomic approval of 1–30 registered Agents; never bypass the owner offer."""
    admin_id=int(admin_id)
    ids=sorted(set(int(sid) for sid in server_ids))
    if admin_id<1 or not ids or len(ids)>30 or any(sid<1 for sid in ids):
        raise ValueError('Select 1–30 valid Agent IDs')
    with db.get_connection() as (conn,cur):
        for sid in ids:
            _approve_in_cursor(cur,admin_id,sid,enabled)
        conn.commit()
    return len(ids)


def approve(db, admin_id, server_id, enabled):
    return approve_many(db,admin_id,[server_id],enabled)


def set_policy(db, strategy):
    if strategy not in POLICIES: raise ValueError('Unsupported balancing policy')
    db.execute('UPDATE monitor_fleet_policy SET strategy=%s WHERE id=1',(strategy,))


def record_probe(db, server_id, ok, latency_ms=None, cpu=None, error_code=None, relay_ready=None):
    # No raw exception strings or secrets in persistent health records.
    if error_code and (len(error_code)>80 or not error_code.replace('_','').isalnum()):
        error_code='AGENT_UNREACHABLE'
    db.execute('''UPDATE monitor_fleet_nodes SET last_probe_ok=%s,last_probe_at=NOW(),
         latency_ms=%s,cpu_pct=%s,error_code=%s,
         relay_ready=COALESCE(%s,relay_ready) WHERE server_id=%s''',
         (bool(ok),latency_ms if ok else None,cpu if ok else None,error_code,(False if not ok else relay_ready),int(server_id)))


def valid_agent_stats(result):
    """TCP reachability or arbitrary JSON is not proof of an operational Agent.

    WSS/TLS/token checks are enforced by the existing transport; this validates
    that the authenticated peer actually speaks the required stats contract.
    """
    if not isinstance(result,dict) or result.get('status')!='Online':return False
    caps=result.get('capabilities')
    if not isinstance(caps,dict) or caps.get('xray_ready') is not True:return False
    try:return 0<=float(result.get('cpu'))<=100 and math.isfinite(float(result['cpu']))
    except (ValueError,TypeError,KeyError):return False


def score(item,strategy):
    """Lower is better; missing metrics are penalised, never turned into zero."""
    if item.get('last_probe_ok') is not True: return math.inf
    if item.get('last_probe_at') is None: return math.inf
    last=item['last_probe_at']
    if last.tzinfo is None: last=last.replace(tzinfo=timezone.utc)
    age=(datetime.now(timezone.utc)-last).total_seconds()
    if not 0<=age<=300: return math.inf
    ping = item.get('latency_ms')
    cpu = item.get('cpu_pct')
    try: ping=float(ping) if ping is not None and 0<=float(ping)<60000 else None
    except (TypeError,ValueError):ping=None
    try: cpu=float(cpu) if cpu is not None and 0<=float(cpu)<=100 else None
    except (TypeError,ValueError):cpu=None
    inflight=max(0, min(100, int(item.get('inflight') or 0)))
    completed=max(0, int(item.get('completed_tests') or 0))
    success=max(0, min(completed, int(item.get('successful_tests') or 0)))
    # No history is not treated as perfect reliability. The queue dimension
    # reflects work claimed, not guessed CPU utilisation.
    reliability=(success+8)/(completed+10)
    queue_penalty=min(1, inflight / 8)
    if strategy=='latency':return ping if ping is not None else math.inf
    if strategy=='load':return (.7*(cpu/100)+.3*queue_penalty) if cpu is not None else math.inf
    if ping is None or cpu is None:return math.inf
    return (.40*min(1,ping/450)+.25*(cpu/100)+.20*queue_penalty
            +.15*(1-reliability))


def choose(rows,strategy='balanced',nonce=0):
    """Select only healthy approved agents; stable tie-break spreads loads."""
    eligible=[r for r in rows if r.get('enabled') and r.get('approved_by') is not None]
    eligible=[r for r in eligible if score(r,strategy)!=math.inf]
    if not eligible:return None
    return min(eligible,key=lambda r:(score(r,strategy), hashlib.blake2s(f'{r["id"]}:{nonce}'.encode(),digest_size=4).digest()))


def _select_in_cursor(cur,uid,admin_id,*,lock=False):
    if not admin_id:return None
    cur.execute('SELECT owner_id FROM sonar_workspaces WHERE member_id=%s',(int(uid),))
    workspace=cur.fetchone()
    owner=int(workspace['owner_id']) if workspace else int(uid)
    cur.execute('SELECT strategy FROM monitor_fleet_policy WHERE id=1')
    strategy_row=cur.fetchone()
    strategy=(strategy_row or {}).get('strategy','balanced')
    if strategy not in POLICIES:strategy='balanced'
    cur.execute('SELECT '+_POOL_COLUMNS+_POOL_FROM+' AND '+_PROBE_CONDITION+
                _RUNNABLE_CONDITION,(int(admin_id),owner,int(admin_id)))
    eligible=[r for r in cur.fetchall() if _is_runnable(r,admin_id,strategy,owner)]
    # Preserve the Iran vantage point when a healthy approved node exists,
    # but do not deny registration simply because only foreign Agents are ready.
    iran=[r for r in eligible if r.get('location_type')=='ir']
    candidate=choose(iran or eligible,strategy,int(uid))
    if not candidate:return None
    # Recheck the selected row, consent and enrollment before returning it.
    cur.execute('SELECT s.id,s.name,s.ip,s.ws_port,s.owner_id,s.location_type'+_POOL_FROM+' AND '+_PROBE_CONDITION+
                 _RUNNABLE_CONDITION+' AND s.id=%s'+(' FOR UPDATE OF f' if lock else ''),
                (int(admin_id),owner,int(admin_id),int(candidate['id'])))
    return cur.fetchone()

def select_monitor_row(db,uid,admin_id):
    """Do not bypass revoked/unhealthy approvals via the legacy monitor flag."""
    with db.get_connection() as (conn,cur):
        return select_monitor_in_cursor(cur,uid,admin_id)

def select_monitor_in_cursor(cur,uid,admin_id):
    return _select_in_cursor(cur,uid,admin_id)

def claim_test_node(db,uid,admin_id):
    """Serialize claims so concurrent probes use current consent and capacity."""
    lease_id=uuid.uuid4().hex
    with db.get_connection() as (conn,cur):
        cur.execute('SELECT pg_advisory_xact_lock(%s)',(78234181950,))
        server=_select_in_cursor(cur,uid,admin_id,lock=True)
        if not server:
            conn.rollback();return None
        cur.execute("""INSERT INTO monitor_fleet_test_leases
           (lease_id,server_id,expires_at) VALUES (%s,%s,NOW()+INTERVAL '5 minutes')""",
           (lease_id,int(server['id'])))
        conn.commit()
        return {**dict(server),'lease_id':lease_id}

def finish_test_node(db,server_id,ok,lease_id):
    # Count completions once only, by deleting the exact lease ID.
    with db.get_connection() as (conn,cur):
        cur.execute('''DELETE FROM monitor_fleet_test_leases
          WHERE lease_id=%s AND server_id=%s RETURNING server_id''',
          (str(lease_id),int(server_id)))
        if not cur.fetchone():
            conn.rollback();return False
        cur.execute('''UPDATE monitor_fleet_nodes SET
           completed_tests=completed_tests+1,
           successful_tests=successful_tests+CASE WHEN %s THEN 1 ELSE 0 END,
           consecutive_failures=CASE WHEN %s THEN 0
             ELSE LEAST(consecutive_failures+1,1000) END,
           last_test_at=NOW() WHERE server_id=%s''',
           (bool(ok),bool(ok),int(server_id)))
        conn.commit()
        return True


async def fleet_heartbeat_job(context):
    """Refresh authenticated WSS telemetry with tight concurrency/time limits."""
    import asyncio
    from core import ServerMonitor
    from database import Database
    from settings import SUPER_ADMIN_ID
    if not SUPER_ADMIN_ID:return
    db=Database()
    try:
        rows=await asyncio.to_thread(relay_candidates,db,SUPER_ADMIN_ID)
        items=[r for r in rows if r['enabled'] and r['approved_by'] is not None]
        # Rotate batches: operators with >60 pooled agents are never starved.
        cursor_row=await asyncio.to_thread(db.execute,'SELECT last_server_id FROM monitor_fleet_policy WHERE id=1',None,'one')
        cursor=int(cursor_row['last_server_id'] or 0) if cursor_row else 0
        after=[r for r in items if int(r['id'])>cursor]
        before=[r for r in items if int(r['id'])<=cursor]
        batch=(after+before)[:60]
        if batch:
            await asyncio.to_thread(db.execute,'UPDATE monitor_fleet_policy SET last_server_id=%s WHERE id=1',(int(batch[-1]['id']),))
    except (psycopg2.OperationalError, PoolError):
        logger.warning('Fleet heartbeat deferred: database unavailable')
        return
    semaphore=asyncio.Semaphore(3)
    async def one(r):
        async with semaphore:
            start=asyncio.get_running_loop().time()
            try:
                result=await asyncio.wait_for(ServerMonitor.ws_send_command(r['ip'],int(r['ws_port']),None,{'action':'get_stats'},timeout=6),timeout=10)
            except asyncio.TimeoutError:
                result={'error':'timeout'}
            except OSError:
                result={'error':'transport_failed'}
            if isinstance(result,dict) and result.get('error_code')=='AGENT_TRANSPORT_LOOKUP_UNAVAILABLE':
                # No Agent observation was possible. Let prior health age out.
                return
            ok=valid_agent_stats(result)
            elapsed=round((asyncio.get_running_loop().time()-start)*1000,1) if ok else None
            error_code=None if ok else ('WSS_TIMEOUT' if isinstance(result,dict) and result.get('error')=='timeout' else 'WSS_VERIFICATION_FAILED')
            try:
                await asyncio.to_thread(record_probe,db,r['id'],ok,elapsed,result.get('cpu') if ok else None,error_code,
                                        (result.get('capabilities') or {}).get('ssh_relay') is True if ok else None)
            except (psycopg2.OperationalError, PoolError):
                # Persistence failed, not the probe. Do not write a second,
                # false observation or let a single node abort the batch.
                logger.warning('Fleet heartbeat observation not saved: database unavailable')
                return
            if ok:
                from agent_traffic import record_sample
                try:await asyncio.to_thread(record_sample,db,r['id'],result)
                except Exception:
                    logger.warning('Agent metering sample failed',exc_info=False)
    await asyncio.gather(*(one(r) for r in batch))


def install_job_schema(db):
    with db.get_connection() as (conn,cur):
        cur.execute('''CREATE TABLE IF NOT EXISTS monitor_fleet_install_jobs(
            id BIGSERIAL PRIMARY KEY, server_id INTEGER REFERENCES servers(id) ON DELETE SET NULL,
            requested_by BIGINT NOT NULL, requested_port INTEGER NOT NULL,
            port_mode TEXT NOT NULL DEFAULT 'stored',
            state TEXT NOT NULL DEFAULT 'queued', stage TEXT NOT NULL DEFAULT 'queued',
            error_code TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )''')
        cur.execute("ALTER TABLE monitor_fleet_install_jobs ADD COLUMN IF NOT EXISTS port_mode TEXT NOT NULL DEFAULT 'stored'")
        cur.execute('CREATE INDEX IF NOT EXISTS monitor_fleet_jobs_pending ON monitor_fleet_install_jobs(state,created_at)')
        conn.commit()


# Sharing a reciprocal workspace expressly includes technical administration.
# It is distinct from an offer to use an already-installed public probe.
INSTALL_SCOPE="""(s.owner_id=%s OR EXISTS (
    SELECT 1 FROM sonar_workspaces w JOIN users u ON u.user_id=w.member_id
    JOIN users root ON root.user_id=w.owner_id
    WHERE w.member_id=%s AND w.owner_id=s.owner_id
      AND u.is_banned=0 AND root.is_banned=0
      AND NOT EXISTS (SELECT 1 FROM pro_team p WHERE p.owner_id=s.owner_id
          AND p.member_id=w.member_id AND p.role NOT IN ('manager','technical'))
) OR EXISTS (
    SELECT 1 FROM sonar_install_grants g JOIN sonar_installation i ON i.id=1 AND i.admin_id=g.admin_id
    JOIN users u ON u.user_id=g.owner_id AND u.is_banned=0
    WHERE g.server_id=s.id AND g.owner_id=s.owner_id AND g.admin_id=%s
))"""


def install_maintenance_schema(db):
    with db.get_connection() as (conn,cur):
        cur.execute('''ALTER TABLE sonar_icmp_policy ADD COLUMN IF NOT EXISTS results JSONB;
            ALTER TABLE monitor_fleet_install_jobs ADD COLUMN IF NOT EXISTS maintenance_build TEXT,
                ADD COLUMN IF NOT EXISTS maintenance_agent BIGINT''')
        conn.commit()


def install_candidates(db,admin_id):
    return db.execute(f"""SELECT s.id,s.name,s.ip,s.ws_port,s.location_type,s.last_agent_status,s.port,s.agent_id IS NOT NULL AS installed
        FROM servers s WHERE s.is_active=1 AND s.location_type IN ('ir','ext')
        AND {INSTALL_SCOPE}
        ORDER BY CASE WHEN s.location_type='ir' THEN 0 ELSE 1 END,s.id LIMIT 500""",
        (int(admin_id),int(admin_id),int(admin_id)),fetch='all')


def queue_installs(db,admin_id,server_ids,mode,maintenance_build=None):
    """Queue authorized servers; repeated requests reuse jobs."""
    import secrets
    if maintenance_build is not None:
        from agent_inventory import bundle_fingerprint
        from pathlib import Path
        if not maintenance_build or mode!='stored' or maintenance_build!=bundle_fingerprint(Path(__file__).parent):
            raise ValueError('Agent package changed; inspect again')
    if mode not in ('stored','automatic'):raise ValueError('Invalid port mode')
    ids=list(dict.fromkeys(int(n) for n in server_ids))
    if not ids or len(ids)>12:raise ValueError('Select 1–12 nodes')
    with db.get_connection() as (conn,cur):
        cur.execute(f'''SELECT s.id,s.ws_port,s.owner_id,s.location_type,s.is_active,s.agent_id,
                       {INSTALL_SCOPE} AS install_allowed FROM servers s
                       WHERE s.id=ANY(%s) ORDER BY s.id FOR UPDATE OF s''',
                       (int(admin_id),int(admin_id),int(admin_id),ids))
        rows=cur.fetchall()
        if (len(rows)!=len(ids) or any(r['location_type'] not in ('ir','ext') or not r['is_active'] or not r['install_allowed'] for r in rows)):
            raise PermissionError('Bulk installation requires an active server in an authorized technical workspace')
        if maintenance_build and any(not r['agent_id'] or not r['ws_port'] for r in rows):
            raise ValueError('Existing Agents only')
        cur.execute("""SELECT id,server_id,requested_by,port_mode,maintenance_build FROM monitor_fleet_install_jobs
                       WHERE server_id=ANY(%s) AND state IN ('queued','running')
                       ORDER BY id FOR UPDATE""",(ids,))
        pending={}
        for job in cur.fetchall():
            sid=int(job['server_id'])
            if sid in pending or int(job['requested_by'])!=int(admin_id) or job['port_mode']!=mode or job.get('maintenance_build')!=maintenance_build:
                raise ValueError('An installation with a different request is already pending')
            pending[sid]=int(job['id'])
        # A second installation worker must not operate on the same host.
        cur.execute("""SELECT 1 FROM web_agent_install_jobs WHERE server_id=ANY(%s)
                       AND state IN ('pending','running') LIMIT 1""",(ids,))
        if cur.fetchone():raise ValueError('An installation from the web panel is already pending')
        job_ids=[]
        for row in rows:
            if int(row['id']) in pending:
                job_ids.append(pending[int(row['id'])])
                continue
            port=int(row['ws_port'] or 8080) if mode=='stored' else secrets.randbelow(40000)+20000
            cur.execute('''INSERT INTO monitor_fleet_install_jobs(server_id,requested_by,requested_port,port_mode,maintenance_build,maintenance_agent)
                           VALUES(%s,%s,%s,%s,%s,%s) RETURNING id''',
                        (row['id'],int(admin_id),port,mode,maintenance_build,row['agent_id'] if maintenance_build else None))
            job_ids.append(int(cur.fetchone()['id']))
        conn.commit()
    return job_ids


def claim_install(db,admin_id):
    with db.get_connection() as (conn,cur):
        cur.execute("""UPDATE monitor_fleet_install_jobs SET state='needs_review',stage='stale_worker',updated_at=NOW()
              WHERE state='running' AND updated_at<NOW()-INTERVAL '25 minutes'""")
        cur.execute('''SELECT id,server_id,requested_port,port_mode,maintenance_build,maintenance_agent FROM monitor_fleet_install_jobs
                    WHERE state='queued' AND requested_by=%s ORDER BY created_at,id
                    FOR UPDATE SKIP LOCKED LIMIT 1''',(int(admin_id),))
        row=cur.fetchone()
        if row:
            cur.execute("UPDATE monitor_fleet_install_jobs SET state='running',stage='preflight',updated_at=NOW() WHERE id=%s",(row['id'],))
        conn.commit()
        return dict(row) if row else None


def job_state(db,job_id,stage,state=None,error_code=None):
    stage=str(stage)[:50]
    if not stage.replace('_','').isalnum():stage='unknown'
    if error_code:
        error_code=str(error_code).split(':',1)[0][:60].upper()
        if not error_code.replace('_','').isalnum():error_code='INSTALL_FAILED'
    logger.info('fleet_install job=%d stage=%s state=%s error=%s',
        int(job_id),stage,state or 'running',error_code or '-')
    db.execute('''UPDATE monitor_fleet_install_jobs SET stage=%s,
       state=COALESCE(%s,state),error_code=%s,updated_at=NOW() WHERE id=%s''',
       (stage,state,error_code,int(job_id)))


async def fleet_install_job(context):
    import asyncio
    from core import ServerMonitor, sec
    from database import Database
    from settings import SUPER_ADMIN_ID
    if not SUPER_ADMIN_ID:return
    db=Database()
    try:
        task=await asyncio.to_thread(claim_install,db,SUPER_ADMIN_ID)
    except (psycopg2.OperationalError, PoolError):
        # Do not replay a possibly committed claim or begin installation.
        # The next scheduled tick will pick up queued or stale work safely.
        logger.warning('Fleet install claim deferred: database unavailable')
        return
    if not task:return
    job_id=task['id']
    logger.info('fleet_start job=%s server=%s',job_id,task['server_id'])
    try:
        server=await asyncio.to_thread(db.execute,
          f"""SELECT s.* FROM servers s WHERE s.id=%s AND s.is_active=1
              AND s.location_type IN ('ir','ext') AND {INSTALL_SCOPE}""",
          (task['server_id'],int(SUPER_ADMIN_ID),int(SUPER_ADMIN_ID),int(SUPER_ADMIN_ID)),'one')
        if not server:
            await asyncio.to_thread(job_state,db,job_id,'not_found','failed','SERVER_NOT_FOUND');return
        build=task.get('maintenance_build')
        if build:
            from agent_inventory import bundle_fingerprint,compare_agent
            from pathlib import Path
            from settings import PROJECT_VERSION
            if (server['agent_id']!=task['maintenance_agent'] or server['ws_port']!=task['requested_port']
                    or build!=bundle_fingerprint(Path(__file__).parent)):
                await asyncio.to_thread(job_state,db,job_id,'changed','needs_review','TARGET_CHANGED')
                return
        def install():
            def progress(stage,_details):job_state(db,job_id,stage)
            return ServerMonitor.install_agent_service(server['ip'],int(server['port']),server['username'],
               sec.decrypt(server['password']),int(task['requested_port']),progress=progress)
        ok,detail=await asyncio.to_thread(install)
        # Only the port-preflight collision is safely retryable: deployment
        # aborts before modifying the remote files or managed service.
        if not ok and task.get('port_mode')=='automatic' and 'AGENT_PORT_CONFLICT' in str(detail):
            import secrets
            for _attempt in range(2):
                new_port=secrets.randbelow(40000)+20000
                if new_port==task['requested_port']:continue
                task['requested_port']=new_port
                await asyncio.to_thread(db.execute,
                    'UPDATE monitor_fleet_install_jobs SET requested_port=%s,stage=%s,updated_at=NOW() WHERE id=%s',
                    (new_port,'retry_free_port',job_id))
                ok,detail=await asyncio.to_thread(install)
                if ok or 'AGENT_PORT_CONFLICT' not in str(detail):break
        if not ok:
            await asyncio.to_thread(job_state,db,job_id,'failed','failed',str(detail));return
        # Hard requirement: verified TLS+Agent token, not just a listening TCP socket.
        start=asyncio.get_running_loop().time()
        response=await asyncio.wait_for(ServerMonitor.ws_send_command(server['ip'],int(task['requested_port']),None,{'action':'get_stats','verify_files':bool(build)},timeout=9),timeout=14)
        actual_rtt=round((asyncio.get_running_loop().time()-start)*1000,1)
        if not valid_agent_stats(response):
            await asyncio.to_thread(job_state,db,job_id,'wss_unverified','needs_review','WSS_HEALTH_FAILED');return
        if build:
            matches=compare_agent(response,PROJECT_VERSION,build,2)['state']=='current' and response.get('disk_build')==build
            await asyncio.to_thread(job_state,db,job_id,'bundle_verified' if matches else 'bundle_mismatch',
                                    'completed' if matches else 'needs_review',None if matches else 'BUNDLE_MISMATCH')
            return
        await asyncio.to_thread(db.update_server_ws_port,int(server['id']),int(task['requested_port']),int(server['owner_id']))
        # Team authorization lets the administrator install for that team, not
        # publish its infrastructure to unrelated customers.
        if int(server['owner_id'])==int(SUPER_ADMIN_ID):
            await asyncio.to_thread(offer,db,int(SUPER_ADMIN_ID),int(server['id']),True)
            await asyncio.to_thread(approve,db,int(SUPER_ADMIN_ID),int(server['id']),True)
            await asyncio.to_thread(record_probe,db,int(server['id']),True,actual_rtt,response.get('cpu'),None,
                                    (response.get('capabilities') or {}).get('ssh_relay') is True)
        from agent_traffic import record_sample
        try:await asyncio.to_thread(record_sample,db,int(server['id']),response)
        except Exception:
            import logging
            logging.getLogger(__name__).exception('Agent initial traffic sample failed')
        await asyncio.to_thread(job_state,db,job_id,'wss_verified','completed')
    except Exception as exc:
        logger.error('Fleet installation failed type=%s',type(exc).__name__)
        try:
            await asyncio.to_thread(job_state,db,job_id,'failed','failed',type(exc).__name__)
        except (psycopg2.OperationalError, PoolError):
            # Running jobs will be flagged for review after the stale timeout.
            logger.warning('Fleet installation state could not be saved; operator review required')


def install_grant_schema(db):
    """Owner-approved installation only. No shell, relay or public probe grant."""
    with db.get_connection() as (conn,cur):
        cur.execute("""
        CREATE TABLE IF NOT EXISTS sonar_install_grants(
          server_id INTEGER PRIMARY KEY REFERENCES servers(id) ON DELETE CASCADE,
          owner_id BIGINT NOT NULL, admin_id BIGINT NOT NULL,
          granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), CHECK(owner_id<>admin_id));
        CREATE OR REPLACE FUNCTION sonar_end_install_grant() RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
          UPDATE monitor_fleet_install_jobs SET state='failed',stage='revoked',
              error_code='GRANT_REVOKED',updated_at=NOW()
            WHERE server_id=OLD.server_id AND requested_by=OLD.admin_id AND state='queued';
          INSERT INTO pro_audit(owner_id,actor_id,event,target)
            VALUES(OLD.owner_id,COALESCE(NULLIF(current_setting('sonar.actor',true),'')::bigint,0),
                   'agent.install_grant.revoked',OLD.server_id::text);
          RETURN OLD;
        END $$;
        DROP TRIGGER IF EXISTS sonar_install_grant_end ON sonar_install_grants;
        CREATE TRIGGER sonar_install_grant_end AFTER DELETE ON sonar_install_grants
          FOR EACH ROW EXECUTE FUNCTION sonar_end_install_grant();
        CREATE OR REPLACE FUNCTION sonar_reset_install_grant() RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
          DELETE FROM sonar_install_grants WHERE server_id=OLD.id;
          RETURN NEW;
        END $$;
        DROP TRIGGER IF EXISTS sonar_install_identity ON servers;
        CREATE TRIGGER sonar_install_identity AFTER UPDATE OF owner_id,ip,port,username,password ON servers
          FOR EACH ROW WHEN ((OLD.owner_id,OLD.ip,OLD.port,OLD.username,OLD.password)
          IS DISTINCT FROM (NEW.owner_id,NEW.ip,NEW.port,NEW.username,NEW.password))
          EXECUTE FUNCTION sonar_reset_install_grant();
        """)
        conn.commit()


def set_install_grant(db,owner,sid,admin,enabled,expected=None):
    from workspace_service import ACTOR_ID,API_TOKEN_WORKSPACE
    if not admin or owner==admin or ACTOR_ID.get()!=owner or API_TOKEN_WORKSPACE.get():
        raise PermissionError
    with db.get_connection() as (conn,cur):
        cur.execute("""SELECT s.ip,s.port,s.username,s.xmin::text AS revision FROM servers s
            JOIN sonar_installation i ON i.id=1 AND i.admin_id=%s
            JOIN users u ON u.user_id=s.owner_id AND u.is_banned=0
            WHERE s.id=%s AND s.owner_id=%s FOR UPDATE OF s""",(admin,sid,owner))
        server=cur.fetchone()
        if not server:raise PermissionError
        if enabled:
            if not expected or server['revision']!=expected:raise ValueError('stale confirmation')
            cur.execute("""INSERT INTO sonar_install_grants(server_id,owner_id,admin_id)
                VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING server_id""",(sid,owner,admin))
            if not cur.fetchone():raise ValueError('existing grant')
            cur.execute("""INSERT INTO pro_audit(owner_id,actor_id,event,target,detail)
                VALUES(%s,%s,'agent.install_grant.created',%s,%s)""",(owner,owner,str(sid),str(admin)))
        else:
            cur.execute('DELETE FROM sonar_install_grants WHERE server_id=%s AND owner_id=%s',(sid,owner))
        conn.commit()


def install_server_cleanup(db):
    """Retire per-server runtime state on all deletion paths, including web SQL."""
    with db.get_connection() as (conn, cur):
        cur.execute("""
        CREATE OR REPLACE FUNCTION sonar_retire_server() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_WHEN='BEFORE' THEN
            PERFORM 1 FROM monitor_fleet_install_jobs WHERE server_id=OLD.id FOR UPDATE;
            PERFORM 1 FROM web_agent_install_jobs WHERE server_id=OLD.id FOR UPDATE;
            IF EXISTS(SELECT FROM monitor_fleet_install_jobs WHERE server_id=OLD.id AND state='running')
               OR EXISTS(SELECT FROM web_agent_install_jobs WHERE server_id=OLD.id AND state='running') THEN
              RAISE EXCEPTION 'AGENT_INSTALL_BUSY' USING ERRCODE='55006';
            END IF;
            DELETE FROM monitor_fleet_install_jobs WHERE server_id=OLD.id;
            RETURN OLD;
          END IF;
          DELETE FROM pro_notification_outbox WHERE owner_id=OLD.owner_id AND
            (event_key LIKE concat('server:',OLD.id,':%') OR event_key LIKE concat('agent:',OLD.id,':%')
             OR event_key LIKE concat('quality:',OLD.id,'-%') OR event_key LIKE concat('resource:',OLD.id,'-%'));
          DELETE FROM server_stats WHERE server_id=OLD.id;
          DELETE FROM pro_favorites WHERE resource_type='server' AND resource_id=OLD.id;
          DELETE FROM pro_tags WHERE resource_type='server' AND resource_id=OLD.id;
          DELETE FROM pro_incidents WHERE resource_type='server' AND resource_id=OLD.id;
          DELETE FROM monitor_relay_affinity WHERE target_key=
             concat('ssh-ir:',OLD.owner_id,':',OLD.id,':',OLD.ip,':',OLD.port);
          UPDATE monitor_fleet_policy SET last_server_id=0 WHERE last_server_id=OLD.id;
          PERFORM 1 FROM agent_nodes WHERE ip=OLD.ip AND ssh_port=OLD.port FOR UPDATE;
          DELETE FROM agent_nodes a WHERE a.ip=OLD.ip AND a.ssh_port=OLD.port
            AND NOT EXISTS(SELECT FROM servers s WHERE s.agent_id=a.id OR (s.ip=a.ip AND s.port=a.ssh_port));
          RETURN OLD;
        END $$;
        CREATE TRIGGER sonar_before_retire BEFORE DELETE ON servers
          FOR EACH ROW EXECUTE FUNCTION sonar_retire_server();
        CREATE TRIGGER sonar_after_retire AFTER DELETE ON servers
          FOR EACH ROW EXECUTE FUNCTION sonar_retire_server();
        """)
        conn.commit()
