"""Additive subscription receipt/status records independent of monitoring Agent.

Subscription source entries remain in tunnel_configs; this table only describes
recent refresh attempts. Neither failed WSS nor test failures delete membership.
"""
from __future__ import annotations

STATES={'saved','fetching','testing','ready','waiting_agent','failed'}


def install_schema(db):
    with db.get_connection() as (conn,cur):
        cur.execute('''CREATE TABLE IF NOT EXISTS sonar_subscription_refresh(
           owner_id BIGINT NOT NULL,
           subscription_id INTEGER NOT NULL REFERENCES tunnel_configs(id) ON DELETE CASCADE,
           status TEXT NOT NULL DEFAULT 'saved',
           started_at TIMESTAMPTZ,
           completed_at TIMESTAMPTZ,
           last_success_at TIMESTAMPTZ,
           last_error_code TEXT,
           extracted_count INTEGER,
           testable_count INTEGER,
           healthy_count INTEGER,
           PRIMARY KEY(owner_id,subscription_id))''')
        conn.commit()



def install_scoped_config_identity(db):
    """Repair only a legacy, unconditional UNIQUE(link) on tunnel_configs.

    The current identity is per owner, type, link and parent. Preserve rows,
    all other constraints, and any index referenced by a foreign key or used
    as replica identity. No CASCADE, no data deletion.
    """
    import logging
    from psycopg2 import sql
    from psycopg2.errors import DependentObjectsStillExist

    log=logging.getLogger(__name__)
    with db.get_connection() as (conn,cur):
        cur.execute("""CREATE UNIQUE INDEX IF NOT EXISTS tunnel_configs_scoped_link_unique
            ON tunnel_configs (owner_id,type,link,(COALESCE(parent_sub_id,0)))""")
        # Confirm PostgreSQL can infer the scoped arbiter before removing an
        # old uniqueness rule. EXPLAIN without ANALYZE does not insert rows.
        cur.execute("""EXPLAIN (COSTS OFF) INSERT INTO tunnel_configs
            (owner_id,type,link) SELECT NULL::BIGINT,'sub_source','' WHERE FALSE
            ON CONFLICT (owner_id,type,link,(COALESCE(parent_sub_id,0))) DO NOTHING""")
        cur.execute("""SELECT i.indexrelid, ns.nspname AS schema_name,
            idx.relname AS index_name, c.conname AS constraint_name
            FROM pg_index i
            JOIN pg_class idx ON idx.oid=i.indexrelid
            JOIN pg_namespace ns ON ns.oid=idx.relnamespace
            JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attname='link'
            LEFT JOIN pg_constraint c ON c.conindid=i.indexrelid AND c.contype='u'
            WHERE i.indrelid='tunnel_configs'::regclass
              AND i.indisunique AND i.indisvalid AND NOT i.indisprimary
              AND NOT i.indisreplident AND i.indnkeyatts=1 AND i.indnatts=1
              AND i.indkey[0]=a.attnum AND i.indpred IS NULL AND i.indexprs IS NULL
              AND NOT EXISTS (SELECT 1 FROM pg_constraint fk
                      WHERE fk.contype='f' AND fk.conindid=i.indexrelid)
            ORDER BY i.indexrelid""")
        legacy=cur.fetchall()
        removed=0
        for row in legacy:
            cur.execute('SAVEPOINT scoped_link_repair')
            try:
                if row['constraint_name']:
                    cur.execute(sql.SQL('ALTER TABLE tunnel_configs DROP CONSTRAINT {}').format(
                        sql.Identifier(row['constraint_name'])))
                else:
                    cur.execute(sql.SQL('DROP INDEX {}.{}').format(
                        sql.Identifier(row['schema_name']),sql.Identifier(row['index_name'])))
                removed+=1
            except DependentObjectsStillExist:
                cur.execute('ROLLBACK TO SAVEPOINT scoped_link_repair')
                log.warning('Legacy link uniqueness retained due to dependent objects; manual review required')
            cur.execute('RELEASE SAVEPOINT scoped_link_repair')
        conn.commit()
        log.info('Scoped config identity verified; removed %s redundant legacy link-only uniqueness rules',removed)

def mark(db,owner,sub_id,status,extracted=None,healthy=None,error=None):
    if status not in STATES:raise ValueError('Invalid subscription refresh state')
    # Only machine-safe error identifiers, never config links or remote response.
    if error and (len(error)>60 or not error.replace('_','').isalnum()):
        error='SUB_REFRESH_FAILED'
    with db.get_connection() as (conn,cur):
        cur.execute('''INSERT INTO sonar_subscription_refresh(owner_id,subscription_id,status,
                 started_at,completed_at,last_success_at,last_error_code,extracted_count,testable_count,healthy_count)
              SELECT %s,s.id,%s,
                 CASE WHEN %s='fetching' THEN NOW() END,
                 CASE WHEN %s IN ('ready','failed','waiting_agent') THEN NOW() END,
                 CASE WHEN %s='ready' THEN NOW() END,
                 %s,%s,%s,%s
              FROM tunnel_configs s WHERE s.id=%s AND s.owner_id=%s AND s.type='sub_source'
              ON CONFLICT(owner_id,subscription_id) DO UPDATE SET
                 status=EXCLUDED.status,
                 started_at=CASE WHEN EXCLUDED.status='fetching' THEN NOW()
                       ELSE sonar_subscription_refresh.started_at END,
                 completed_at=CASE WHEN EXCLUDED.status IN ('ready','failed','waiting_agent')
                       THEN NOW() ELSE NULL END,
                 last_success_at=COALESCE(EXCLUDED.last_success_at,sonar_subscription_refresh.last_success_at),
                 last_error_code=EXCLUDED.last_error_code,
                 extracted_count=COALESCE(EXCLUDED.extracted_count,sonar_subscription_refresh.extracted_count),
                 testable_count=COALESCE(EXCLUDED.testable_count,sonar_subscription_refresh.testable_count),
                 healthy_count=COALESCE(EXCLUDED.healthy_count,sonar_subscription_refresh.healthy_count)''',
             (int(owner),status,status,status,status,error,extracted,extracted,healthy,int(sub_id),int(owner)))
        conn.commit()


def summaries(db,owner):
    return [dict(r) for r in db.execute('''SELECT s.id,s.name,s.added_at,
            COALESCE(r.status,'saved') AS refresh_status,
            r.started_at,r.completed_at,r.last_success_at,r.last_error_code,
            r.extracted_count,r.healthy_count,
            COUNT(c.id) AS stored_count,
            COUNT(c.id) FILTER (WHERE c.last_status='OK') AS tested_healthy_count
          FROM tunnel_configs s
          LEFT JOIN sonar_subscription_refresh r ON r.subscription_id=s.id AND r.owner_id=s.owner_id
          LEFT JOIN tunnel_configs c ON c.parent_sub_id=s.id AND c.owner_id=s.owner_id AND c.type='sub_item'
          WHERE s.owner_id=%s AND s.type='sub_source'
          GROUP BY s.id,r.status,r.started_at,r.completed_at,r.last_success_at,
                   r.last_error_code,r.extracted_count,r.healthy_count
          ORDER BY s.id DESC LIMIT 150''',(int(owner),),fetch='all')]
