"""Sonar Radar Pro data layer. All queries are owner-scoped and parameterized.
Schema changes are additive; no legacy user or config data is modified.
Call using asyncio.to_thread() from Telegram/web async handlers.
"""
from __future__ import annotations
from datetime import datetime, timezone
import json
import re
from database import Database
from operational_history import ssh_select

SCHEMA = (
 """CREATE TABLE IF NOT EXISTS pro_favorites (
 owner_id BIGINT NOT NULL, resource_type VARCHAR(12) NOT NULL CHECK(resource_type IN ('server','config')),
 resource_id INTEGER NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 PRIMARY KEY(owner_id,resource_type,resource_id))""",
 """CREATE TABLE IF NOT EXISTS pro_tags (
 owner_id BIGINT NOT NULL,resource_type VARCHAR(12) NOT NULL CHECK(resource_type IN ('server','config')),
 resource_id INTEGER NOT NULL,tag VARCHAR(40) NOT NULL,created_at TIMESTAMPTZ DEFAULT NOW(),
 PRIMARY KEY(owner_id,resource_type,resource_id,tag))""",
 """CREATE TABLE IF NOT EXISTS pro_metrics (
 id BIGSERIAL PRIMARY KEY,owner_id BIGINT NOT NULL,config_id INTEGER NOT NULL,
 region VARCHAR(80) NOT NULL,ok BOOLEAN NOT NULL,ping DOUBLE PRECISION,jitter DOUBLE PRECISION,
 down_mbps DOUBLE PRECISION,up_mbps DOUBLE PRECISION,measured_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""",
 """CREATE INDEX IF NOT EXISTS pro_metrics_lookup ON pro_metrics(owner_id,config_id,measured_at DESC)""",
 """CREATE TABLE IF NOT EXISTS pro_incidents (
 id BIGSERIAL PRIMARY KEY,owner_id BIGINT NOT NULL,resource_type VARCHAR(12) NOT NULL,
 resource_id INTEGER NOT NULL,kind VARCHAR(50) NOT NULL,title VARCHAR(240) NOT NULL,
 severity VARCHAR(12) NOT NULL DEFAULT 'warning',status VARCHAR(12) NOT NULL DEFAULT 'open',
 occurrences INTEGER NOT NULL DEFAULT 1,opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),resolved_at TIMESTAMPTZ,ack_by BIGINT)""",
 """CREATE UNIQUE INDEX IF NOT EXISTS pro_incident_active_unique
 ON pro_incidents(owner_id,resource_type,resource_id,kind) WHERE status <> 'resolved'""",
 """CREATE INDEX IF NOT EXISTS pro_incident_owner_status ON pro_incidents(owner_id,status,updated_at DESC)""",
 """CREATE TABLE IF NOT EXISTS pro_audit (
 id BIGSERIAL PRIMARY KEY,owner_id BIGINT NOT NULL,actor_id BIGINT NOT NULL,
 event VARCHAR(60) NOT NULL,target VARCHAR(120) NOT NULL DEFAULT '',
 detail TEXT NOT NULL DEFAULT '',created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""",
 """CREATE INDEX IF NOT EXISTS pro_audit_owner ON pro_audit(owner_id,created_at DESC)""",
 """CREATE TABLE IF NOT EXISTS pro_team (
 owner_id BIGINT NOT NULL,member_id BIGINT NOT NULL,role VARCHAR(10) NOT NULL
 CHECK(role IN ('manager','viewer')),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 PRIMARY KEY(owner_id,member_id),CHECK(owner_id<>member_id))""",
 """CREATE INDEX IF NOT EXISTS pro_team_member ON pro_team(member_id)""",
 """CREATE TABLE IF NOT EXISTS pro_rules (
 id BIGSERIAL PRIMARY KEY,owner_id BIGINT NOT NULL,event VARCHAR(30) NOT NULL,
 action VARCHAR(30) NOT NULL CHECK(action IN ('notify','digest')),
 enabled BOOLEAN NOT NULL DEFAULT TRUE,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""",
 """CREATE TABLE IF NOT EXISTS pro_preferences (
 owner_id BIGINT PRIMARY KEY,quiet_start SMALLINT,quiet_end SMALLINT,
 daily_digest BOOLEAN NOT NULL DEFAULT FALSE,multi_probe BOOLEAN NOT NULL DEFAULT FALSE,
 last_digest_date DATE, timezone VARCHAR(64) NOT NULL DEFAULT 'UTC', CHECK(quiet_start IS NULL OR quiet_start BETWEEN 0 AND 23),
 CHECK(quiet_end IS NULL OR quiet_end BETWEEN 0 AND 23))""",
 """CREATE TABLE IF NOT EXISTS pro_migrations (version INTEGER PRIMARY KEY,applied_at TIMESTAMPTZ DEFAULT NOW())""",
 "ALTER TABLE pro_preferences ADD COLUMN IF NOT EXISTS timezone VARCHAR(64) NOT NULL DEFAULT 'UTC'",
 """CREATE TABLE IF NOT EXISTS pro_server_monitor_state (
 owner_id BIGINT NOT NULL, server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
 consecutive_failures INTEGER NOT NULL DEFAULT 0,
 last_status VARCHAR(12) NOT NULL DEFAULT 'up',
 generation BIGINT NOT NULL DEFAULT 0,
 last_checked_at TIMESTAMPTZ, last_online_at TIMESTAMPTZ,
 PRIMARY KEY(owner_id,server_id))""",
 """CREATE TABLE IF NOT EXISTS pro_notification_outbox (
 id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL,
 event_key VARCHAR(100) NOT NULL UNIQUE, event_type VARCHAR(32) NOT NULL,
 message TEXT NOT NULL, attempts SMALLINT NOT NULL DEFAULT 0,
 next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 claimed_until TIMESTAMPTZ,
 sent_at TIMESTAMPTZ, skipped_at TIMESTAMPTZ, dead_at TIMESTAMPTZ,
 last_error VARCHAR(100),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""",
 """CREATE INDEX IF NOT EXISTS pro_outbox_pending ON pro_notification_outbox(next_attempt_at,id)
 WHERE sent_at IS NULL AND skipped_at IS NULL AND dead_at IS NULL""",
 """CREATE TABLE IF NOT EXISTS pro_job_cursors (
 name VARCHAR(40) PRIMARY KEY, last_id BIGINT NOT NULL DEFAULT 0,
 updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""",
)


def install_schema(db=None):
    db = db or Database()
    with db.get_connection() as (conn, cur):
        for stmt in SCHEMA:
            cur.execute(stmt)
        cur.execute('INSERT INTO pro_migrations(version) VALUES (5) ON CONFLICT DO NOTHING')
        conn.commit()


def install_icmp_policy(db):
    with db.get_connection() as (conn,cur):
        cur.execute("""CREATE TABLE IF NOT EXISTS sonar_icmp_policy(
            server_id BIGINT PRIMARY KEY REFERENCES servers(id) ON DELETE CASCADE,
            owner_id BIGINT NOT NULL, target TEXT NOT NULL, consent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            due TIMESTAMPTZ NOT NULL DEFAULT NOW(), measured TIMESTAMPTZ, loss REAL,
            streak SMALLINT NOT NULL DEFAULT 0, alerted BOOLEAN NOT NULL DEFAULT FALSE);
            CREATE INDEX IF NOT EXISTS sonar_icmp_due ON sonar_icmp_policy(due);
            CREATE OR REPLACE FUNCTION sonar_clear_icmp() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                DELETE FROM sonar_icmp_policy WHERE server_id=OLD.id;
                RETURN NEW;
            END; $$;
            DROP TRIGGER IF EXISTS sonar_icmp_reset ON servers;
            CREATE TRIGGER sonar_icmp_reset AFTER UPDATE OF owner_id,ip,agent_id ON servers
            FOR EACH ROW WHEN (OLD.owner_id IS DISTINCT FROM NEW.owner_id OR OLD.ip IS DISTINCT FROM NEW.ip
                OR OLD.agent_id IS DISTINCT FROM NEW.agent_id) EXECUTE FUNCTION sonar_clear_icmp()""")
        conn.commit()


def install_regional_dns(db):
    with db.get_connection() as (conn,cur):
        cur.execute("ALTER TABLE pro_services ADD COLUMN IF NOT EXISTS regional_dns JSONB NOT NULL DEFAULT '{}'::jsonb")
        conn.commit()


def install_dns_state(db):
    with db.get_connection() as (conn,cur):
        cur.execute("""ALTER TABLE pro_services
            ADD COLUMN IF NOT EXISTS dns_failures SMALLINT NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS dns_successes SMALLINT NOT NULL DEFAULT 0""")
        conn.commit()


def install_path_quality(db):
    with db.get_connection() as (conn,cur):
        cur.execute("ALTER TABLE servers ADD COLUMN IF NOT EXISTS path_quality JSONB")
        conn.commit()


def install_heartbeat_state(db):
    with db.get_connection() as (conn,cur):
        cur.execute("""ALTER TABLE servers
            ADD COLUMN IF NOT EXISTS quick_resource_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS quick_agent_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS quick_agent_failures SMALLINT NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS quick_agent_ref BIGINT""")
        conn.commit()


def install_resource_thresholds(db):
    with db.get_connection() as (conn,cur):
        cur.execute("ALTER TABLE servers ADD COLUMN IF NOT EXISTS resource_thresholds JSONB")
        conn.commit()


def install_server_alert_preferences(db):
    with db.get_connection() as (conn, cur):
        cur.execute("""ALTER TABLE pro_preferences
            ADD COLUMN IF NOT EXISTS notify_server_down BOOLEAN NOT NULL DEFAULT TRUE,
            ADD COLUMN IF NOT EXISTS notify_server_recovery BOOLEAN NOT NULL DEFAULT TRUE,
            ADD COLUMN IF NOT EXISTS server_failure_threshold SMALLINT
                CHECK (server_failure_threshold BETWEEN 1 AND 10)""")
        conn.commit()


def _resource_table(kind):
    if kind == 'server': return 'servers'
    if kind == 'config': return 'tunnel_configs'
    raise ValueError('Unsupported resource')


class ProStore:
    def __init__(self, db=None): self.db = db or Database()

    def role(self, user_id, owner_id):
        user_id,owner_id=int(user_id),int(owner_id)
        if user_id==owner_id: return 'owner'
        row=self.db.execute('SELECT role FROM pro_team WHERE owner_id=%s AND member_id=%s',
                            (owner_id,user_id),fetch='one')
        if row: return row['role']
        if callable(getattr(self.db,'workspace_owner',None)) and self.db.workspace_owner(user_id)==owner_id: return 'manager'
        return None

    def require(self, actor, owner, write=False):
        role=self.role(actor,owner)
        if role not in (('owner','manager','technical','monitor','server') if write else ('owner','manager','technical','monitor','server','viewer','auditor')):
            raise PermissionError('Not authorized for this workspace')
        allowed, _ = (self.db.check_access(owner) if write else getattr(self.db,'check_read_access',self.db.check_access)(owner))
        if not allowed:
            raise PermissionError('Workspace owner is inactive')
        return role

    def workspace(self, actor, owner=None):
        shared=self.db.workspace_owner(actor) if callable(getattr(self.db,'workspace_owner',None)) else int(actor)
        owner=int(owner or shared)
        if owner==int(actor): owner=shared
        self.require(actor,owner)
        # A valid member never overrides a suspended/expired workspace owner.
        # The check is repeated for every resource and write operation.
        allowed, _ = getattr(self.db,'check_read_access',self.db.check_access)(owner)
        if not allowed:
            raise PermissionError('Workspace owner is inactive')
        return owner

    def resource(self,owner,kind,rid):
        table=_resource_table(kind)
        return self.db.execute(f'SELECT id,name FROM {table} WHERE owner_id=%s AND id=%s',
                               (owner,int(rid)),fetch='one')

    def summary(self, actor, owner=None):
        owner=self.workspace(actor,owner)
        with self.db.get_connection() as (conn,cur):
            cur.execute("""SELECT COUNT(*) total,COUNT(*) FILTER(WHERE is_active=1) active,
                COUNT(*) FILTER(WHERE LOWER(last_status) IN ('offline','down','fail')) failed
                FROM servers WHERE owner_id=%s""",(owner,)); servers=cur.fetchone()
            cur.execute("""SELECT COUNT(*) total,COUNT(*) FILTER(WHERE last_status='OK') healthy,
                COUNT(*) FILTER(WHERE last_status='Fail') failed
                FROM tunnel_configs WHERE owner_id=%s AND type IN ('single','sub_item','json')""",(owner,)); configs=cur.fetchone()
            cur.execute("SELECT COUNT(*) n FROM pro_incidents WHERE owner_id=%s AND status<>'resolved'",(owner,))
            inc=cur.fetchone()['n']
            cur.execute("""SELECT COUNT(*) total, COUNT(*) FILTER(WHERE status='up') up,
                COUNT(*) FILTER(WHERE status='down') down,
                COUNT(*) FILTER(WHERE status='paused') paused FROM pro_services WHERE owner_id=%s""",(owner,))
            services=cur.fetchone()
            cur.execute("SELECT MAX(measured_at) last FROM pro_metrics WHERE owner_id=%s",(owner,))
            stamp=cur.fetchone()['last']
        return {'owner_id':owner,'servers':dict(servers),'configs':dict(configs),
                'incidents':inc,'services':dict(services),'last_test_at':stamp.isoformat() if stamp else None}

    def list_resources(self,actor,kind,owner=None,term='',tag=None,favorites=False,page=1,per_page=12,include_total=False):
        owner=self.workspace(actor,owner)
        table=_resource_table(kind)
        page=max(1,min(int(page),10000));per_page=max(1,min(int(per_page),50))
        sql=f"SELECT r.id,r.name,r.last_status,{'r.ip,r.port,r.is_active,r.location_type,r.last_checked_at,r.agent_last_seen,r.last_agent_status,CASE WHEN r.last_cpu BETWEEN 0 AND 100 THEN r.last_cpu END AS last_cpu,CASE WHEN r.last_ram BETWEEN 0 AND 100 THEN r.last_ram END AS last_ram,CASE WHEN r.last_disk BETWEEN 0 AND 100 THEN r.last_disk END AS last_disk' if kind=='server' else 'r.type,r.last_ping,r.last_jitter,r.quality_score'}, EXISTS(SELECT 1 FROM pro_favorites f WHERE f.owner_id=r.owner_id AND f.resource_type=%s AND f.resource_id=r.id) favorite {', '+ssh_select('r') if kind=='server' else ''} FROM {table} r WHERE r.owner_id=%s"
        params=[kind,owner]
        if kind=='config':sql+=" AND r.type IN ('single','sub_item','json','sub_source')"
        if term:
            sql+=' AND (r.name ILIKE %s'+(' OR r.ip ILIKE %s' if kind=='server' else '')+')'
            needle='%'+term[:80].replace('%',r'\%').replace('_',r'\_')+'%'
            params.extend([needle]* (2 if kind=='server' else 1))
        if favorites:
            sql+=' AND EXISTS (SELECT 1 FROM pro_favorites f WHERE f.owner_id=r.owner_id AND f.resource_type=%s AND f.resource_id=r.id)'
            params.append(kind)
        if tag:
            sql+=' AND EXISTS (SELECT 1 FROM pro_tags t WHERE t.owner_id=r.owner_id AND t.resource_type=%s AND t.resource_id=r.id AND t.tag=%s)'
            params.extend([kind,tag[:40]])
        if include_total:
            # The count always contributes a row, even when OFFSET empties
            # the requested page. Both reads share one PostgreSQL snapshot.
            sql=f'''WITH matched AS ({sql})
                SELECT page_rows.*,counts._total
                FROM (SELECT COUNT(*) AS _total FROM matched) counts
                LEFT JOIN LATERAL (
                    SELECT * FROM matched ORDER BY favorite DESC,id DESC LIMIT %s OFFSET %s
                ) page_rows ON TRUE
                ORDER BY page_rows.favorite DESC,page_rows.id DESC'''
        else:
            sql+=' ORDER BY favorite DESC,r.id DESC LIMIT %s OFFSET %s'
        params.extend([per_page,(page-1)*per_page])
        rows=[dict(r) for r in self.db.execute(sql,params,fetch='all')]
        if include_total:
            total=rows[0]['_total']
            rows=[row for row in rows if row['id'] is not None]
            for row in rows:row.pop('_total',None)
            return rows,int(total)
        return rows

    def toggle_favorite(self,actor,owner,kind,rid):
        self.require(actor,owner,write=True)
        if not self.resource(owner,kind,rid):raise ValueError('Resource not found')
        with self.db.get_connection() as (conn,cur):
            cur.execute('DELETE FROM pro_favorites WHERE owner_id=%s AND resource_type=%s AND resource_id=%s RETURNING resource_id',(owner,kind,rid))
            was=cur.fetchone() is not None
            if not was:
                cur.execute('INSERT INTO pro_favorites(owner_id,resource_type,resource_id) VALUES (%s,%s,%s)',(owner,kind,rid))
            conn.commit()
        self.audit(owner,actor,'favorite_changed',f'{kind}:{rid}',str(not was))
        return not was

    def add_tag(self,actor,owner,kind,rid,tag):
        self.require(actor,owner,write=True)
        tag=tag.strip().lower()
        if not 1<=len(tag)<=32 or not re.fullmatch(r'[\w\-\u0600-\u06ff ]+',tag):raise ValueError('Invalid tag')
        if not self.resource(owner,kind,rid):raise ValueError('Resource not found')
        self.db.execute('INSERT INTO pro_tags(owner_id,resource_type,resource_id,tag) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',(owner,kind,rid,tag))
        self.audit(owner,actor,'tag_added',f'{kind}:{rid}',tag)

    def tags(self,actor,owner=None):
        owner=self.workspace(actor,owner)
        return self.db.execute('SELECT tag,count(*) n FROM pro_tags WHERE owner_id=%s GROUP BY tag ORDER BY n DESC,tag LIMIT 40',(owner,),fetch='all')

    def record_metric(self,owner,config_id,region,ok,ping=None,jitter=None,down=None,up=None):
        with self.db.get_connection() as (conn,cur):
            cur.execute('SELECT id FROM tunnel_configs WHERE owner_id=%s AND id=%s FOR NO KEY UPDATE',
                        (owner,config_id))
            if not cur.fetchone():
                return False
            cur.execute('''INSERT INTO pro_metrics(owner_id,config_id,region,ok,ping,jitter,down_mbps,up_mbps)
                           VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
                        (owner,config_id,str(region)[:80],bool(ok),ping,jitter,down,up))
            conn.commit()
        return True

    def history(self,actor,config_id,owner=None,days=7):
        owner=self.workspace(actor,owner)
        if not self.resource(owner,'config',config_id):raise PermissionError('Unknown config')
        days=max(1,min(int(days),30))
        return self.db.execute('''SELECT m.region,m.ok,m.ping,m.jitter,m.down_mbps,m.up_mbps,m.measured_at
          FROM pro_metrics m JOIN tunnel_configs c ON c.id=m.config_id AND c.owner_id=m.owner_id
          WHERE m.owner_id=%s AND m.config_id=%s
            AND (c.catalog_changed_at IS NULL OR m.measured_at>=c.catalog_changed_at)
            AND m.measured_at>NOW()-(LEAST(%s,sonar_retention_days(m.owner_id))*INTERVAL '1 day')
          ORDER BY m.measured_at DESC,m.id DESC LIMIT 600''',(owner,config_id,days),fetch='all')

    def rankings(self,actor,owner=None,limit=10):
        owner=self.workspace(actor,owner)
        q='''SELECT c.id,c.name,c.last_status,c.last_ping,c.last_jitter,c.catalog_changed_at,
           m.region,m.ok,m.ping measured_ping,m.jitter measured_jitter
           FROM tunnel_configs c LEFT JOIN LATERAL (
             SELECT region,ok,ping,jitter FROM pro_metrics
             WHERE owner_id=c.owner_id AND config_id=c.id
               AND (c.catalog_changed_at IS NULL OR measured_at>=c.catalog_changed_at)
             ORDER BY measured_at DESC,id DESC LIMIT 1
           ) m ON TRUE WHERE c.owner_id=%s AND c.type IN ('single','sub_item','json')
           ORDER BY c.id DESC LIMIT 300'''
        rows=self.db.execute(q,(owner,),fetch='all')
        from pro_scoring import score_config
        results=[]
        for r in rows:
            if r['ok'] is not None:
                ok,ping,jitter = r['ok'],r['measured_ping'],r['measured_jitter']
            elif r['catalog_changed_at'] is None and r['last_status'] in ('OK','Fail'):
                ok = r['last_status']=='OK'
                ping,jitter = (r['last_ping'],r['last_jitter']) if ok else (None,None)
            else:
                ok = ping = jitter = None
            value=score_config(ping,jitter,ok) if ok is not None else None
            results.append({'id':r['id'],'name':r['name'],'score':value,'ping':ping,'jitter':jitter,
                            'status':r['last_status'] if ok is not None else 'Unknown',
                            'region':r['region'] or ('legacy' if ok is not None else None)})
        return sorted(results,key=lambda r:r['score'] if r['score'] is not None else -1,
                      reverse=True)[:max(1,min(30,int(limit)))]

    def record_server_observation(self,owner,sid,online,threshold,name,detail='',notify=True):
        """Commit the stable state and alert from a definite or indeterminate sample."""
        with self.db.get_connection() as (conn,cur):
            event,count,generation=self.record_server_transition(cur,owner,sid,online,threshold,name,detail,notify)
            conn.commit()
        self.publish_server_transition(event,owner,sid,name,generation)
        return event,count

    @staticmethod
    def record_path_quality(cur,owner,sid,server,signal,metrics):
        """Keep transport RTT distinct from Agent command turnaround."""
        import math
        from logging_config import redact
        def reading(key):
            value=metrics.get(key) if signal is True else None
            if type(value) in (float,int) and 0<=value<=60000 and math.isfinite(value):
                return round(value,2)
            return None
        rtt=reading('rtt_ms')
        response=reading('response_ms')
        old=server['path_quality'] or {}
        state={'rtt_ms':rtt,'response_ms':response}
        for key,value,warn,critical,label in (
                ('rtt',rtt,300,800,'رفت‌وبرگشت WebSocket'),
                ('response',response,1000,1600,'زمان پاسخ Agent')):
            previous=old.get(key,0) if server['recent_quality'] else 0
            if value is None:
                state[key]=0
                continue
            if value>=warn:
                streak=min(3,max(0,previous)+1)
            elif value<warn*0.8:
                streak=max(-2,min(0,previous)-1)
            else:
                streak=0
            state[key]=streak
            if streak not in (3,-2) or not server['resources_enabled']:
                continue
            kind='quality_'+key
            if streak==3:
                severity='critical' if value>=critical else 'warning'
                cur.execute("""INSERT INTO pro_incidents(owner_id,resource_type,resource_id,kind,title,severity)
                    VALUES(%s,'server',%s,%s,%s,%s)
                    ON CONFLICT(owner_id,resource_type,resource_id,kind) WHERE status<>'resolved'
                    DO NOTHING RETURNING id""",(owner,sid,kind,'افزایش '+label,severity))
                phase='high'
                header=('🚨' if severity=='critical' else '⚠️')+' افزایش '+label
            else:
                cur.execute("""UPDATE pro_incidents SET status='resolved',resolved_at=NOW(),updated_at=NOW()
                    WHERE owner_id=%s AND resource_type='server' AND resource_id=%s AND kind=%s
                    AND status<>'resolved' RETURNING id""",(owner,sid,kind))
                phase='recovery'
                header='✅ بهبود '+label
            event=cur.fetchone()
            if event:
                ident=event['id']
                name=' '.join(redact(str(server['name'])).split())[:120]
                message=f'{header}\nسرور: {name} (#{sid})\nآخرین اندازه‌گیری: {value:g} میلی‌ثانیه\nشناسه اختلال: {ident}'
                cur.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                    VALUES(%s,%s,%s,%s) ON CONFLICT(event_key) DO NOTHING""",
                    (owner,f'quality:{sid}-{key}:{ident}:{phase}','quality_'+phase,message))
        from psycopg2.extras import Json
        cur.execute("UPDATE servers SET path_quality=%s WHERE id=%s AND owner_id=%s",(Json(state),sid,owner))

    @staticmethod
    def record_agent_path(cur,owner,sid,name,healthy,notify):
        """Track an enrolled Agent path independently from host availability."""
        from logging_config import redact
        label=' '.join(redact(str(name)).split())[:120]
        if healthy:
            cur.execute("""UPDATE pro_incidents SET status='resolved',resolved_at=NOW(),updated_at=NOW()
                WHERE owner_id=%s AND resource_type='server' AND resource_id=%s
                AND kind='agent_path' AND status<>'resolved' RETURNING id,
                EXTRACT(EPOCH FROM NOW()-opened_at)::bigint AS elapsed""",(owner,sid))
            row=cur.fetchone()
            if not row:
                return
            phase='recovery'
            message=f"✅ ارتباط با Agent پس از {row['elapsed']} ثانیه برقرار شد."
        else:
            cur.execute("""INSERT INTO pro_incidents(owner_id,resource_type,resource_id,kind,title,severity)
                VALUES(%s,'server',%s,'agent_path',%s,'warning')
                ON CONFLICT(owner_id,resource_type,resource_id,kind) WHERE status<>'resolved'
                DO NOTHING RETURNING id""",(owner,sid,f'اختلال ارتباط با Agent در {label}'))
            row=cur.fetchone()
            if not row:
                return
            phase='down'
            message='⚠️ ارتباط با Agent در سه بررسی برقرار نشد. پورت SSH پاسخ می‌دهد.'
        if notify:
            ident=row['id']
            cur.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                VALUES(%s,%s,%s,%s) ON CONFLICT(event_key) DO NOTHING""",
                (owner,f'agent:{sid}:{ident}:{phase}','agent_'+phase,
                 f'{message}\nسرور: {label} (#{sid})\nشناسه اختلال: {ident}'))

    @staticmethod
    def record_resource_alerts(cur,owner,sid,name,stats,overrides=None):
        """Caller holds the server row lock. Missing readings never imply recovery."""
        import math
        from logging_config import redact
        cur.execute("""SELECT key,value FROM settings WHERE owner_id=%s AND key IN
            ('cpu_threshold','ram_threshold','disk_threshold','resource_cooldown_seconds')""",(owner,))
        policy={r['key']:r['value'] for r in cur.fetchall()}
        for key in ('cpu_threshold','ram_threshold','disk_threshold'):
            if isinstance(overrides,dict) and type(overrides.get(key)) is int and 1<=overrides[key]<=100:
                policy[key]=overrides[key]
        def setting(key,default,low,high):
            try:
                return max(low,min(high,int(policy.get(key,default))))
            except (TypeError,ValueError,OverflowError):
                return default
        cooldown=setting('resource_cooldown_seconds',600,60,86400)
        label=' '.join(redact(str(name)).split())[:120]
        cur.execute("""SELECT id,kind,severity,status,EXTRACT(EPOCH FROM updated_at-opened_at) AS previous_age,
            EXTRACT(EPOCH FROM NOW()-opened_at)::bigint AS elapsed
            FROM pro_incidents WHERE owner_id=%s AND resource_type='server' AND resource_id=%s
            AND kind IN ('resource_cpu','resource_ram','resource_disk') AND status<>'resolved'
            FOR UPDATE""",(owner,sid))
        active={r['kind']:r for r in cur.fetchall()}
        for metric,default in (('cpu',80),('ram',80),('disk',90)):
            value=stats.get(metric)
            if isinstance(value,bool):
                continue
            try:
                value=float(value)
            except (TypeError,ValueError,OverflowError):
                continue
            if not math.isfinite(value) or not 0<=value<=100:
                continue
            limit=setting(metric+'_threshold',default,1,100)
            kind='resource_'+metric
            prior=active.get(kind)
            severity='critical' if metric=='cpu' and value>=95 else 'warning'
            title=f'مصرف بالای {metric.upper()} در {label}'
            if value<limit:
                if not prior:
                    continue
                ident=prior['id']
                cur.execute("""UPDATE pro_incidents SET status='resolved',resolved_at=NOW(),
                    updated_at=NOW() WHERE id=%s""",(ident,))
                phase='recovery'
                header=f"✅ بازگشت مصرف {metric.upper()} به محدوده مجاز پس از {prior['elapsed']} ثانیه"
            elif not prior:
                cur.execute("""INSERT INTO pro_incidents(owner_id,resource_type,resource_id,kind,title,severity)
                    VALUES(%s,'server',%s,%s,%s,%s) RETURNING id""",(owner,sid,kind,title,severity))
                ident=cur.fetchone()['id']
                phase='open'
                header=('🚨 وضعیت بحرانی | ' if severity=='critical' else '⚠️ ')+title
            else:
                ident=prior['id']
                elevated=severity=='critical' and prior['severity']!='critical'
                cur.execute("""UPDATE pro_incidents SET occurrences=occurrences+1,updated_at=NOW(),
                    severity=CASE WHEN %s THEN 'critical' ELSE severity END WHERE id=%s""",(elevated,ident))
                if elevated:
                    phase='critical'
                    header='🚨 تشدید مصرف CPU'
                elif prior['previous_age']<cooldown<=prior['elapsed'] and prior['status']=='open':
                    # At most one reminder per incident, even after worker restart.
                    phase='reminder'
                    header='⚠️ ادامه مصرف بالا'
                else:
                    continue
            key=f'resource:{sid}-{metric}:{ident}:{phase}'
            message=(f'{header}\nسرور: {label} (#{sid})\n{metric.upper()}: {value:.1f}% | حد: {limit}%'
                     f'\nشناسه اختلال: {ident}')
            cur.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                VALUES(%s,%s,%s,%s) ON CONFLICT(event_key) DO NOTHING""",
                (owner,key,'resource_'+phase,message))

    def record_server_transition(self,cur,owner,sid,online,threshold,name,detail='',notify=True):
        """Apply the transition in the caller's observation transaction."""
        threshold=max(1,int(threshold))
        cur.execute('''INSERT INTO pro_server_monitor_state(owner_id,server_id)
            VALUES(%s,%s) ON CONFLICT(owner_id,server_id) DO NOTHING''',(owner,sid))
        cur.execute('''SELECT consecutive_failures,last_status,generation,
            NOW() AS observed_at,
            (SELECT opened_at FROM pro_incidents WHERE owner_id=%s AND resource_type='server'
                AND resource_id=%s AND kind='server_down' AND status<>'resolved') AS outage_at,
            (SELECT server_failure_threshold FROM pro_preferences WHERE owner_id=%s) AS threshold
            FROM pro_server_monitor_state WHERE owner_id=%s AND server_id=%s FOR UPDATE''',
            (owner,sid,owner,owner,sid))
        previous=cur.fetchone()
        if not previous:raise ValueError('Server monitor state unavailable')
        threshold = previous.get('threshold') or threshold
        previous_fail=int(previous['consecutive_failures'])
        count=min(2147483647,previous_fail+1) if online is False else 0
        was_down=previous['last_status']=='down'
        event=('recovery' if online and was_down else
               'failure' if online is False and count>=threshold and not was_down else None)
        status='down' if event=='failure' or (was_down and online is not True) else 'up'
        generation=int(previous['generation'])+(1 if event else 0)
        cur.execute('''UPDATE pro_server_monitor_state
            SET consecutive_failures=%s,last_status=%s,generation=%s,
                last_checked_at=NOW(),last_online_at=CASE WHEN %s THEN NOW() ELSE last_online_at END
            WHERE owner_id=%s AND server_id=%s''',
            (count,status,generation,bool(online),owner,sid))
        if event=='failure':
            cur.execute('''INSERT INTO pro_incidents(owner_id,resource_type,resource_id,kind,title,severity)
                VALUES(%s,'server',%s,'server_down',%s,'critical')
                ON CONFLICT(owner_id,resource_type,resource_id,kind) WHERE status<>'resolved'
                DO UPDATE SET occurrences=pro_incidents.occurrences+1,updated_at=NOW()''',
                (owner,sid,f'قطع ارتباط با {str(name)[:140]}'))
        elif event=='recovery':
            cur.execute('''UPDATE pro_incidents SET status='resolved',resolved_at=NOW(),updated_at=NOW()
                WHERE owner_id=%s AND resource_type='server' AND resource_id=%s
                AND kind='server_down' AND status<>'resolved' ''',(owner,sid))
        if event and notify:
            from logging_config import redact
            server_label = f"سرور: {' '.join(redact(str(name)).split())[:120]} (#{sid})"
            if event == 'failure':
                reason = ' '.join(redact(str(detail or '')).split())[:160]
                message = (f'🚨 قطع ارتباط با سرور\n{server_label}\n'
                           f'تعداد بررسی ناموفق متوالی: {count}')
                if reason:
                    message += f'\nجزئیات آخرین بررسی: {reason}'
            else:
                message = f'✅ اتصال سرور دوباره برقرار شد\n{server_label}'
            observed=previous.get('observed_at')
            if observed:
                # Count confirmed incidents only, never consecutive failed checks.
                cur.execute("""SELECT count(*) AS total FROM pro_incidents
                    WHERE owner_id=%s AND resource_type='server' AND resource_id=%s
                    AND kind='server_down' AND opened_at BETWEEN %s-INTERVAL '15 minutes' AND %s""",
                    (owner,sid,observed,observed))
                recent=cur.fetchone()['total']
                if recent>=3:
                    message+=f'\n🔁 ارتباط ناپایدار | {recent} قطعی تأییدشده در ۱۵ دقیقهٔ اخیر'
                    if event=='failure':
                        cur.execute("""UPDATE pro_incidents SET title=%s
                            WHERE owner_id=%s AND resource_type='server' AND resource_id=%s
                            AND kind='server_down' AND status<>'resolved'""",
                            (f'ارتباط ناپایدار | {recent} قطعی در ۱۵ دقیقه | {server_label}',owner,sid))
                from zoneinfo import ZoneInfo
                stamp=observed.astimezone(ZoneInfo('Asia/Tehran')).strftime('%Y-%m-%d %H:%M:%S')
                incident_generation=generation if event=='failure' else generation-1
                message+=f'\nزمان ثبت (تهران): {stamp}\nشناسه اختلال: {sid}-{incident_generation}'
                if event=='recovery' and previous.get('outage_at'):
                    elapsed=max(0,int((observed-previous['outage_at']).total_seconds()))
                    minutes,seconds=divmod(elapsed,60)
                    message+=f'\nاز تشخیص قطعی تا بازیابی: {minutes} دقیقه و {seconds} ثانیه'
            cur.execute('''INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                SELECT %s,%s,%s,%s
                WHERE COALESCE((SELECT CASE WHEN %s THEN notify_server_down
                                           ELSE notify_server_recovery END
                                FROM pro_preferences WHERE owner_id=%s), TRUE)
                ON CONFLICT(event_key) DO NOTHING''',
                (owner,f'server:{sid}:{generation}',
                 'server_down' if event=='failure' else 'recovery',message,event=='failure',owner))
        return event,count,generation

    def publish_server_transition(self,event,owner,sid,name,generation):
        if event=='failure':
            try:
                from enterprise_runtime import enqueue_webhook_event
                enqueue_webhook_event(self.db,owner,'server.offline',{'server_id':int(sid),'name':str(name)[:120]},
                                      event_key=f'server-offline:{sid}:{generation}')
            except Exception:
                pass

    def incident(self,owner,kind,rid,event,title,severity='warning',active=True):
        _resource_table(kind)
        if not self.resource(owner,kind,rid):return None
        with self.db.get_connection() as (conn,cur):
            row = self.write_incident(cur,owner,kind,rid,event,title,severity,active)
            conn.commit()
        self.publish_incident(row,owner,kind,rid,event,active)
        return dict(row) if row else None

    def write_incident(self,cur,owner,kind,rid,event,title,severity='warning',active=True):
        if active:
            cur.execute('''INSERT INTO pro_incidents(owner_id,resource_type,resource_id,kind,title,severity)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(owner_id,resource_type,resource_id,kind)
            WHERE status <> 'resolved' DO UPDATE SET occurrences=pro_incidents.occurrences+1,
            updated_at=NOW(),severity=EXCLUDED.severity RETURNING id,occurrences''',
            (owner,kind,rid,event,title[:240],severity))
        else:
            cur.execute('''UPDATE pro_incidents SET status='resolved',resolved_at=NOW(),updated_at=NOW()
                 WHERE owner_id=%s AND resource_type=%s AND resource_id=%s AND kind=%s
                 AND status<>'resolved' RETURNING id,occurrences''',(owner,kind,rid,event))
        return cur.fetchone()

    def publish_incident(self,row,owner,kind,rid,event,active):
        if row:
            try:
                from enterprise_runtime import enqueue_webhook_event
                enqueue_webhook_event(self.db,owner,'incident.opened' if active else 'incident.resolved',
                    {'incident_id':int(row['id']),'resource_type':kind,'resource_id':int(rid),'kind':event},
                    event_key=f'incident:{row["id"]}:{"open" if active else "resolved"}:{row.get("occurrences",1)}')
            except Exception:
                pass

    def incidents(self,actor,owner=None,status='open',limit=20):
        owner=self.workspace(actor,owner)
        sql='SELECT id,resource_type,resource_id,kind,title,severity,status,occurrences,opened_at,updated_at FROM pro_incidents WHERE owner_id=%s'
        params=[owner]
        if status in ('open','acknowledged','resolved'):sql+=' AND status=%s';params.append(status)
        elif status!='all':sql+=" AND status<>'resolved'"
        sql+=' ORDER BY updated_at DESC LIMIT %s';params.append(max(1,min(100,int(limit))))
        return self.db.execute(sql,params,fetch='all')

    def acknowledge(self,actor,owner,incident_id):
        self.require(actor,owner,write=True)
        result=self.db.execute("UPDATE pro_incidents SET status='acknowledged',ack_by=%s,updated_at=NOW() WHERE id=%s AND owner_id=%s AND status='open' RETURNING id",(actor,incident_id,owner),fetch='one')
        if result:self.audit(owner,actor,'incident_ack',str(incident_id))
        return bool(result)

    def audit(self,owner,actor,event,target='',detail=''):
        # Do not store credentials, links or full command text in audit details.
        from logging_config import redact
        self.db.execute('INSERT INTO pro_audit(owner_id,actor_id,event,target,detail) VALUES(%s,%s,%s,%s,%s)',(owner,actor,redact(event)[:60],redact(target)[:120],redact(detail)[:200]))

    def audit_rows(self,actor,owner=None):
        owner=self.workspace(actor,owner)
        return self.db.execute('SELECT actor_id,event,target,detail,created_at FROM pro_audit WHERE owner_id=%s ORDER BY id DESC LIMIT 40',(owner,),fetch='all')

    def preferences(self,actor,owner=None):
        owner=self.workspace(actor,owner)
        row=self.db.execute('SELECT * FROM pro_preferences WHERE owner_id=%s',(owner,),fetch='one')
        return dict(row) if row else {'owner_id':owner,'daily_digest':False,'multi_probe':False,'quiet_start':None,'quiet_end':None,'timezone':'UTC',
                                          'notify_server_down':True,'notify_server_recovery':True,'server_failure_threshold':None}

    def set_preference(self,actor,owner,key,val):
        self.require(actor,owner,write=True)
        if key not in ('daily_digest','multi_probe','quiet_start','quiet_end','timezone',
                       'notify_server_down','notify_server_recovery','server_failure_threshold'):
            raise ValueError('Unknown setting')
        if key in ('notify_server_down','notify_server_recovery') and not isinstance(val,bool):
            raise ValueError('Notification preference must be a boolean')
        if key == 'server_failure_threshold':
            if val is not None and (type(val) is not int or not 1 <= val <= 10):
                raise ValueError('Server failure threshold must be an integer between 1 and 10')
        elif key == 'timezone':
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            if not isinstance(val,str) or len(val)>64:
                raise ValueError('Invalid timezone')
            try: ZoneInfo(val)
            except (ZoneInfoNotFoundError,ValueError): raise ValueError('Unknown timezone')
        elif key in ('quiet_start','quiet_end'):
            if val is not None and not 0<=int(val)<=23:raise ValueError('Hour range: 0-23')
            val=None if val is None else int(val)
        else: val=bool(val)
        self.db.execute(f'''INSERT INTO pro_preferences(owner_id,{key}) VALUES(%s,%s)
                            ON CONFLICT(owner_id) DO UPDATE SET {key}=EXCLUDED.{key}''',(owner,val))
        self.audit(owner,actor,'preference',key,str(val))

    def digest_due(self):
        return self.db.execute('''SELECT owner_id FROM pro_preferences WHERE daily_digest=TRUE
            AND (last_digest_date IS NULL OR last_digest_date<CURRENT_DATE)''',fetch='all')

    def mark_digest(self,owner):
        self.db.execute('UPDATE pro_preferences SET last_digest_date=CURRENT_DATE WHERE owner_id=%s',(owner,))

    def enqueue_digest(self,owner,message):
        """Queue today's digest once in the durable outbox.

        The outbox row (unique per owner and day) plus the per-destination
        delivery receipt make the digest idempotent: a crash after Telegram
        accepts the message can no longer send it twice on the next cycle.
        Quiet hours, channel routing and tenant checks are applied by the
        shared flush_notifications pipeline at delivery time.
        """
        with self.db.get_connection() as (conn,cur):
            cur.execute('SELECT last_digest_date FROM pro_preferences WHERE owner_id=%s FOR UPDATE',(owner,))
            if not cur.fetchone():
                conn.commit();return False
            cur.execute('SELECT CURRENT_DATE::text AS day')
            day=cur.fetchone()['day']
            cur.execute('''INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                VALUES(%s,%s,'digest',%s) ON CONFLICT(event_key) DO NOTHING''',
                (owner,f'digest:{int(owner)}:{day}',str(message)[:3500]))
            cur.execute('UPDATE pro_preferences SET last_digest_date=CURRENT_DATE WHERE owner_id=%s',(owner,))
            conn.commit()
        return True

    def team(self,actor,owner=None):
        owner=self.workspace(actor,owner)
        legacy=self.db.execute('SELECT member_id,role,created_at FROM pro_team WHERE owner_id=%s ORDER BY member_id LIMIT 50',(owner,),fetch='all')
        members={int(row['member_id']):dict(row) for row in legacy}
        shared=self.db.execute('SELECT member_id,joined_at FROM sonar_workspaces WHERE owner_id=%s AND member_id<>%s',(owner,owner),fetch='all')
        for member in shared:
            members.setdefault(int(member['member_id']),{'member_id':member['member_id'],'role':'manager','created_at':member['joined_at']})
        return list(members.values())[:50]

    def set_member(self,actor,owner,member,role):
        from control_store import Control
        if role=='remove':return Control(self).role(actor,int(member),role)
        existing=self.db.execute('SELECT 1 FROM pro_team WHERE owner_id=%s AND member_id=%s',(owner,member),fetch='one')
        if existing:return Control(self).role(actor,int(member),role)
        return Control(self).invite(actor,int(member),role)

    def rules(self,actor,owner=None):
        owner=self.workspace(actor,owner)
        return self.db.execute('SELECT id,event,action,enabled FROM pro_rules WHERE owner_id=%s ORDER BY id DESC LIMIT 40',(owner,),fetch='all')

    def set_rule(self,actor,owner,event,action,enabled):
        self.require(actor,owner,write=True)
        if event not in ('probe_failure','server_down','recovery'):raise ValueError('Unsupported event')
        if action not in ('notify','digest'):raise ValueError('Unsupported action')
        # Independent named rule; fail safe. No SSH or destructive operations.
        with self.db.get_connection() as(conn,cur):
            cur.execute('SELECT id FROM pro_rules WHERE owner_id=%s AND event=%s AND action=%s FOR UPDATE',
                        (owner,event,action))
            rows=cur.fetchall()
            if rows:
                cur.execute('UPDATE pro_rules SET enabled=%s WHERE owner_id=%s AND id=%s',
                            (bool(enabled),owner,rows[0]['id']))
            else:
                cur.execute('INSERT INTO pro_rules(owner_id,event,action,enabled) VALUES(%s,%s,%s,%s)',
                            (owner,event,action,bool(enabled)))
            conn.commit()
        self.audit(owner,actor,'rule',event,f'{action}:{enabled}')
        if action=='digest' and enabled:
            self.set_preference(actor,owner,'daily_digest',True)

    def should_notify(self,owner,event):
        # Only explicit "notify" rules may silence alerts. A rule that merely
        # adds the event to the digest (action='digest') must never suppress
        # the immediate notification; without a notify rule the legacy
        # behaviour (notify) is kept.
        rows=self.db.execute("SELECT enabled FROM pro_rules WHERE owner_id=%s AND event=%s AND action='notify'",
                             (owner,event),fetch='all')
        if not rows:return True
        return any(bool(r['enabled']) for r in rows)

    def cleanup(self,metrics_days=30,audit_days=90):
        with self.db.get_connection() as (conn,cur):
            cur.execute("DELETE FROM pro_metrics WHERE measured_at < NOW()-(%s*INTERVAL '1 day')",(metrics_days,))
            cur.execute("DELETE FROM pro_audit WHERE created_at < NOW()-(%s*INTERVAL '1 day')",(audit_days,))
            # Keep recent delivery receipts for incident investigation;
            # avoid unbounded growth after failed/blocked Telegram delivery.
            cur.execute("""DELETE FROM pro_notification_outbox
                WHERE (sent_at IS NOT NULL AND sent_at<NOW()-INTERVAL '30 days')
                   OR (skipped_at IS NOT NULL AND skipped_at<NOW()-INTERVAL '30 days')
                   OR (dead_at IS NOT NULL AND dead_at<NOW()-INTERVAL '90 days')""")
            cur.execute("DELETE FROM pro_favorites f WHERE (resource_type='server' AND NOT EXISTS(SELECT 1 FROM servers s WHERE s.id=f.resource_id AND s.owner_id=f.owner_id)) OR (resource_type='config' AND NOT EXISTS(SELECT 1 FROM tunnel_configs c WHERE c.id=f.resource_id AND c.owner_id=f.owner_id))")
            cur.execute("DELETE FROM pro_tags t WHERE (resource_type='server' AND NOT EXISTS(SELECT 1 FROM servers s WHERE s.id=t.resource_id AND s.owner_id=t.owner_id)) OR (resource_type='config' AND NOT EXISTS(SELECT 1 FROM tunnel_configs c WHERE c.id=t.resource_id AND c.owner_id=t.owner_id))")
            conn.commit()
