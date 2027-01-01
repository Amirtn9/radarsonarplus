"""Opt-in real PostgreSQL tests; creates and drops only a new random test DB.

Run with SONAR_TEST_DB_DSN pointing at a dedicated PostgreSQL test administrator.
No existing application database is migrated or restored by these tests.
"""
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

DSN = os.getenv('SONAR_TEST_DB_DSN')
pytestmark = pytest.mark.skipif(not DSN, reason='SONAR_TEST_DB_DSN is required for real PostgreSQL tests')
ROOT = Path(__file__).resolve().parents[1]


def test_database_log_windows_purge_rollback_and_operational_data(isolated_database):
    from datetime import datetime, timedelta, timezone
    from log_management import LogStore
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    db, _ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'preserve admin')")
    db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'preserve node','127.0.0.1')")
    logs = LogStore(db, 901)
    now = datetime.now(timezone.utc)
    rows = [(now-timedelta(hours=hours), 'ERROR' if hours==30 else 'INFO', 'node',
             'test', f'age-{hours}', 'recorded') for hours in (1,30,100,200)]
    logs.write(rows)
    for hours, expected in (('24',1),('48',2),('168',3),('all',4)):
        assert logs.list(901, hours)['total'] == expected
    assert logs.list(901,'all',level='ERROR')['total'] == 1
    assert logs.list(901,'custom',now-timedelta(hours=40),now-timedelta(hours=2))['total'] == 1
    assert len(logs.list(901,'all',page=2,per_page=2)['items']) == 2
    pro = ProStore(db)
    pro.audit(901,901,'test',detail='password=never-persist-this')
    assert 'never-persist-this' not in db.execute('SELECT detail FROM pro_audit',fetch='one')['detail']
    # Inject a real database failure after application-log deletion has run.
    db.execute('''CREATE FUNCTION reject_log_purge() RETURNS trigger LANGUAGE plpgsql
        AS $$ BEGIN RAISE EXCEPTION 'injected purge failure'; END $$''')
    db.execute('''CREATE TRIGGER reject_log_purge BEFORE DELETE ON pro_audit
        FOR EACH ROW EXECUTE FUNCTION reject_log_purge()''')
    with pytest.raises(Exception, match='injected purge failure'):
        logs.clear(901,'DELETE ALL LOGS')
    assert logs.list(901,'all')['total'] == 5
    db.execute('DROP TRIGGER reject_log_purge ON pro_audit')
    assert logs.clear(901,'DELETE ALL LOGS')['ok']
    assert logs.list(901,'all')['total'] == 0
    # The writer can receive old queued batches after the purge completes.
    logs.write(rows)
    assert logs.list(901,'all')['total'] == 0
    fresh = datetime.now(timezone.utc)
    logs.write([(fresh,'INFO','system','test','new event','recorded')])
    assert logs.list(901,'all')['total'] == 1
    assert db.execute('SELECT full_name FROM users WHERE user_id=901',fetch='one')['full_name'] == 'preserve admin'
    assert db.execute('SELECT name FROM servers WHERE owner_id=901',fetch='one')['name'] == 'preserve node'


@pytest.fixture
def isolated_database(monkeypatch, tmp_path):
    import psycopg2
    from psycopg2 import sql
    import database
    name = 'sonar_review_' + uuid.uuid4().hex
    admin = psycopg2.connect(DSN)
    admin.autocommit = True
    with admin.cursor() as cursor:
        cursor.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    config = psycopg2.extensions.parse_dsn(DSN)
    config['dbname'] = name
    monkeypatch.setattr(database, 'DB_CONFIG', config)
    previous = database.Database._instance
    database.Database._instance = None
    db = database.Database()
    monkeypatch.setenv('SONAR_STATE_DIR', str(tmp_path))
    # Router factories capture their service stores at import time. A prior
    # API unit test may already have imported the portal with a different DB.
    if 'pro_portal' in sys.modules:
        import importlib
        importlib.reload(sys.modules['pro_portal'])
    try:
        yield db, config
    finally:
        if db.pool:
            db.pool.closeall()
        database.Database._instance = previous
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
        admin.close()


def test_database_disconnect_preserves_the_original_error_and_releases_the_pool_slot(isolated_database):
    import psycopg2

    db, config = isolated_database
    with psycopg2.connect(**config) as control, control.cursor() as killer:
        with pytest.raises(psycopg2.OperationalError):
            with db.get_connection() as (conn, cur):
                cur.execute('SELECT pg_backend_pid() AS pid')
                killer.execute('SELECT pg_terminate_backend(%s,5000)', (cur.fetchone()['pid'],))
                assert killer.fetchone()[0]
                cur.execute('SELECT 1')
    assert db.execute('SELECT 1 AS ready', fetch='one')['ready'] == 1


def test_parallel_startup_and_upgrade_preserve_existing_rows(isolated_database):
    db, config = isolated_database
    # Existing core installation with real, preserved application data.
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'preserve me')")
    env = os.environ.copy()
    for key in ('dbname', 'user', 'host', 'port', 'password'):
        env['SONAR_DB_' + {'dbname': 'NAME'}.get(key, key.upper())] = str(config.get(key, ''))
    command = [sys.executable, '-c',
               'from database import Database; from schema_migrations import run_startup_migrations; '
               'run_startup_migrations(Database())']
    children = [subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for _ in range(2)]
    for child in children:
        out, err = child.communicate(timeout=30)
        assert child.returncode == 0, (out + err).decode()
    from schema_migrations import run_startup_migrations
    assert run_startup_migrations(db) == []
    assert db.execute('SELECT full_name FROM users WHERE user_id=901', fetch='one')['full_name'] == 'preserve me'
    assert db.execute('SELECT COUNT(*) AS n FROM sonar_schema_migrations', fetch='one')['n'] == 37


def test_upgrade_from_695_schema_and_failed_migration_preserve_credentials(isolated_database,monkeypatch,tmp_path):
    from contextlib import contextmanager
    import schema_migrations,log_management
    from secret_crypto import Security
    db,_=isolated_database
    registry=schema_migrations._registry()
    # 6.9.5 ends at migration 13; create that real predecessor schema first.
    with monkeypatch.context() as previous:
        previous.setattr(schema_migrations,'_registry',lambda:tuple(item for item in registry if item[0]<=13))
        schema_migrations.run_startup_migrations(db)
    security=Security(tmp_path/'upgrade-key.key')
    credential=security.encrypt('synthetic-preserved-password')
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'upgrade owner')")
    server=db.execute("INSERT INTO servers(owner_id,name,ip,password) VALUES(901,'upgrade server','192.0.2.1',%s) RETURNING id",(credential,),fetch='one')['id']
    db.execute("INSERT INTO settings(owner_id,key,value) VALUES(901,'upgrade_fixture','preserve setting')")
    db.execute("INSERT INTO tunnel_configs(owner_id,type,name,link) VALUES(901,'single','upgrade config','vless://synthetic-upgrade-fixture')")
    db.execute("INSERT INTO pro_application_logs(created_at,level,category,source,message) VALUES(NOW(),'INFO','system','fixture','legacy record')")
    installer=log_management.install_reliability_schema
    class FailingCursor:
        def __init__(self,cur):self.cur=cur
        def execute(self,sql,*args,**kwargs):
            if sql.startswith('CREATE UNIQUE INDEX IF NOT EXISTS pro_application_logs_event'):
                # A real PostgreSQL error after ALTER must roll back that ALTER.
                return self.cur.execute('SELECT 1/0')
            return self.cur.execute(sql,*args,**kwargs)
        def __getattr__(self,name):return getattr(self.cur,name)
    class FailingDatabase:
        @contextmanager
        def get_connection(self):
            with db.get_connection() as (conn,cur):yield conn,FailingCursor(cur)
    with monkeypatch.context() as failure:
        failure.setattr(log_management,'install_reliability_schema',lambda unused:installer(FailingDatabase()))
        import psycopg2
        with pytest.raises(psycopg2.errors.DivisionByZero):schema_migrations.run_startup_migrations(db)
    assert db.execute("SELECT COUNT(*) n FROM information_schema.columns WHERE table_name='pro_application_logs' AND column_name='event_id'",fetch='one')['n']==0
    assert db.execute('SELECT COUNT(*) n FROM sonar_schema_migrations WHERE version=14',fetch='one')['n']==0
    assert schema_migrations.run_startup_migrations(db)==['log_reliability','web_login_security','billing','independent_quotas','account_controls','product_workflows','web_session_columns','operational_history','config_catalog','server_alert_preferences','config_observation_reliability','financial_event_dates','scoped_config_identity','workspace_plan_entitlement','agent_install_grants','server_resource_thresholds','heartbeat_state','path_quality','service_dns_state','icmp_policy','config_speed_state','regional_dns','fleet_maintenance_and_ping','server_cleanup']
    assert db.execute('SELECT full_name FROM users WHERE user_id=901',fetch='one')['full_name']=='upgrade owner'
    saved=db.execute('SELECT password FROM servers WHERE id=%s',(server,),fetch='one')['password']
    assert saved==credential and security.decrypt(saved)=='synthetic-preserved-password'
    assert db.execute("SELECT value FROM settings WHERE owner_id=901 AND key='upgrade_fixture'",fetch='one')['value']=='preserve setting'
    assert db.execute("SELECT COUNT(*) n FROM tunnel_configs WHERE owner_id=901 AND name='upgrade config'",fetch='one')['n']==1
    assert db.execute("SELECT message FROM pro_application_logs WHERE source='fixture'",fetch='one')['message']=='legacy record'


def test_log_retry_deduplication_and_purge_spool(isolated_database):
    from datetime import datetime,timezone
    from schema_migrations import run_startup_migrations
    from log_management import LogStore
    from log_spool import LogSpool
    db,_=isolated_database;run_startup_migrations(db)
    logs=LogStore(db,901)
    row=(datetime.now(timezone.utc),'INFO','system','fixture','retry fixture','recorded',str(uuid.uuid4()))
    logs.write([row])
    # Simulate replay after a commit succeeded but the acknowledgement was lost.
    logs.write([row])
    assert logs.list(901,'all')['total']==1
    spool=LogSpool();spool.add([row])
    try:
        assert logs.clear(901,'DELETE ALL LOGS')['retry_spool']=='cleared'
        assert spool.count()==0
        logs.write([row])
        assert logs.list(901,'all')['total']==0
    finally:spool.close()


def test_multi_source_log_purge_job_reports_partial_and_preserves_data(isolated_database,monkeypatch):
    from datetime import datetime,timezone
    from schema_migrations import run_startup_migrations
    from log_management import LogStore
    import log_purge
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'preserve owner')")
    server=db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'preserve host','192.0.2.1') RETURNING id",fetch='one')['id']
    LogStore(db,901).write([(datetime.now(timezone.utc),'INFO','system','fixture','old event','recorded')])
    jobs=log_purge.PurgeJobs(db,901)
    with pytest.raises(PermissionError):jobs.create(902,'DELETE ALL LOGS',True)
    created=jobs.create(901,'DELETE ALL LOGS',True)
    assert jobs.create(901,'DELETE ALL LOGS',True)['id']==created['id']
    with pytest.raises(log_purge.PurgeScopeConflict):jobs.create(901,'DELETE ALL LOGS',False)
    with pytest.raises(PermissionError):jobs.read(902,created['id'])
    monkeypatch.setattr(log_purge,'request_local',lambda:{'sources':{
        'application_files':{'status':'cleared'},'installer_file':{'status':'cleared'},
        'namespace_journal':{'status':'cleared'},'shared_journal':{'status':'blocked_shared'}}})
    monkeypatch.setattr(log_purge,'request_remote',lambda server:{'ok':True,'sources':{'agent_files':{'status':'cleared'}}})
    jobs.run(jobs.claim())
    result=jobs.read(901,created['id'])
    assert result['state']=='partial'
    assert result['result']['sources']['shared_journal']['status']=='blocked_shared'
    assert result['result']['remote'][str(server)]['ok'] is True
    assert LogStore(db,901).list(901,'all')['total']==0
    assert db.execute('SELECT name FROM servers WHERE id=%s',(server,),fetch='one')['name']=='preserve host'
    assert db.execute('SELECT full_name FROM users WHERE user_id=901',fetch='one')['full_name']=='preserve owner'
    next_job=jobs.create(901,'DELETE ALL LOGS',False)
    jobs.claim();jobs.recover()
    assert jobs.read(901,next_job['id'])['state']=='interrupted'
    assert jobs.claim() is None


def test_log_purge_cookie_auth_requires_csrf_and_admin(isolated_database, monkeypatch):
    from fastapi.testclient import TestClient
    from schema_migrations import run_startup_migrations
    from web_login import create_session
    import pro_portal
    db, _ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Admin'),(902,'Ordinary')")
    monkeypatch.setattr(pro_portal.store,'db',db)
    monkeypatch.setattr(pro_portal,'SUPER_ADMIN_ID',901)
    monkeypatch.setenv('SONAR_WEB_ORIGIN','https://testserver')
    client = TestClient(pro_portal.app,base_url='https://testserver')
    session, csrf = create_session(db,901)
    client.cookies.set('sonar_web_session',session)
    body = {'confirmation':'DELETE ALL LOGS'}
    assert client.request('DELETE','/api/admin/logs',json=body).status_code == 403
    headers = {'Origin':'https://testserver','X-CSRF-Token':csrf}
    assert client.request('DELETE','/api/admin/logs',headers=headers,json=body).status_code == 200
    session, csrf = create_session(db,902)
    client.cookies.set('sonar_web_session',session)
    headers['X-CSRF-Token'] = csrf
    assert client.request('DELETE','/api/admin/logs',headers=headers,json=body).status_code == 403


def test_encrypted_backup_restore_is_atomic(isolated_database, monkeypatch, tmp_path):
    from cryptography.fernet import Fernet
    from enterprise_runtime import create_encrypted_backup, restore_encrypted_backup
    db, config = isolated_database
    monkeypatch.setenv('SONAR_BACKUP_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('SONAR_BACKUP_DIR', str(tmp_path))
    db.execute('CREATE TABLE review_data(id INTEGER PRIMARY KEY, value TEXT)')
    db.execute("INSERT INTO review_data VALUES(1,'original')")
    create_encrypted_backup(config, 'snapshot.enc')
    db.execute("UPDATE review_data SET value='changed'")
    assert restore_encrypted_backup(config, 'snapshot.enc', confirm=True)['restored']
    assert db.execute('SELECT value FROM review_data', fetch='one')['value'] == 'original'
    # Restoring the snapshot would remove a table required by this new view.
    # A failed DROP must roll back earlier DROP/CREATE operations as well.
    db.execute('CREATE VIEW review_dependency AS SELECT * FROM review_data')
    db.execute("UPDATE review_data SET value='must survive failure'")
    with pytest.raises(RuntimeError, match='PG_RESTORE_FAILED'):
        restore_encrypted_backup(config, 'snapshot.enc', confirm=True)
    assert db.execute('SELECT value FROM review_dependency', fetch='one')['value'] == 'must survive failure'
    assert db.execute('SELECT COUNT(*) AS n FROM users', fetch='one')['n'] == 0


def test_web_miniapp_authentication_tenancy_and_pdf(isolated_database, monkeypatch):
    import hashlib
    import hmac
    import json
    import time
    from urllib.parse import urlencode
    from fastapi.testclient import TestClient
    from schema_migrations import run_startup_migrations
    from web_login import issue_code
    db, config = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Owner'),(902,'Other tenant')")
    from secret_crypto import Security
    security = Security(Path(os.environ['SONAR_STATE_DIR']) / 'secret.key')
    credential = security.encrypt('test-only-ssh-password')
    owned = db.execute("INSERT INTO servers(owner_id,name,ip,port,username,password) VALUES(901,'Owned server','192.0.2.1',22,'audit',%s) RETURNING id", (credential,), fetch='one')['id']
    other = db.execute("INSERT INTO servers(owner_id,name,ip,port,username,password) VALUES(902,'Private other tenant','192.0.2.2',22,'audit',%s) RETURNING id", (credential,), fetch='one')['id']
    monkeypatch.setenv('SONAR_BOT_TOKEN', '123456:local-test-token-never-used-remotely')
    monkeypatch.setenv('SONAR_WEB_ORIGIN', 'https://testserver')
    import web_reporting
    async def idle_collector(db,stop):await stop.wait()
    monkeypatch.setattr(web_reporting,'observation_worker',idle_collector)
    import pro_portal
    monkeypatch.setattr(pro_portal.store, 'db', db)
    with TestClient(pro_portal.app, base_url='https://testserver') as client:
        assert client.get('/healthz').status_code == 200
        assert client.get('/readyz').status_code == 200
        with monkeypatch.context() as missing_token:
            missing_token.setattr(pro_portal, 'get_bot_token', lambda: '')
            readiness = client.get('/readyz')
            assert readiness.status_code == 503
            assert readiness.json() == {'ready': False, 'db': 'ok', 'auth': 'unconfigured'}
        assert client.get('/api/summary').status_code == 401
        code = issue_code(db, 901)
        headers = {'Origin': 'https://testserver'}
        login = client.post('/api/web/login', json={'code': code}, headers=headers)
        assert login.status_code == 200, login.text
        assert 'HttpOnly' in login.headers['set-cookie'] and 'Secure' in login.headers['set-cookie']
        assert client.post('/api/web/login', json={'code': code}, headers=headers).status_code == 401
        for endpoint in ('summary', 'resources/server', 'resources/config', 'subscriptions', 'rankings',
                         'incidents', 'notifications/delivery', 'audit', 'tags', 'team', 'preferences',
                         'me', 'rules', 'services', 'reports/overview', 'enterprise/health', 'enterprise/operations',
                         'enterprise/analytics', 'enterprise/health/policy', 'enterprise/backups/schedules',
                         'enterprise/tokens', 'enterprise/webhooks', 'enterprise/agent/rollouts'):
            response = client.get('/api/' + endpoint)
            assert response.status_code == 200, (endpoint, response.status_code, response.text)
        public_guide=client.get('/api/guide/public')
        assert public_guide.status_code==200
        assert all(not chapter['admin'] for chapter in public_guide.json()['chapters'])
        assert all(not chapter['admin'] for chapter in client.get('/api/guide?admin=true').json()['chapters'])
        with monkeypatch.context() as admin_role:
            admin_role.setattr(pro_portal,'SUPER_ADMIN_ID',901)
            response=client.get('/api/guide')
            assert any(chapter['admin'] for chapter in response.json()['chapters'])
            assert 'no-store' in response.headers['cache-control']
        report=client.get('/api/reports/overview').json()
        assert [row['id'] for row in report['servers']]==[owned]
        exported=client.get('/api/reports/servers.csv')
        assert exported.status_code==200 and 'Owned server' in exported.text and 'Private other tenant' not in exported.text
        assert client.get('/api/summary?owner=902').status_code == 403
        details = client.get(f'/api/console/servers/{owned}')
        assert details.status_code == 200, details.text
        assert 'password' not in details.json() and credential not in details.text
        assert client.get(f'/api/console/servers/{other}').status_code == 404
        resources = client.get('/api/resources/server').text
        assert 'Owned server' in resources and 'Private other tenant' not in resources
        assert client.post('/api/web/logout', headers=headers).status_code == 403
        csrf_headers = {**headers, 'X-CSRF-Token': login.json()['csrf']}
        assert client.post('/api/web/logout', headers=csrf_headers).status_code == 200
        assert client.get('/api/summary').status_code == 401
        fields = {'auth_date': str(int(time.time())), 'user': json.dumps({'id': 901})}
        secret = hmac.new(b'WebAppData', os.environ['SONAR_BOT_TOKEN'].encode(), hashlib.sha256).digest()
        fields['hash'] = hmac.new(secret, '\n'.join(f'{k}={v}' for k,v in sorted(fields.items())).encode(), hashlib.sha256).hexdigest()
        with monkeypatch.context() as miniapp_origin:
            miniapp_origin.delenv('SONAR_WEB_ORIGIN',raising=False)
            assert client.post('/api/web/login',json={'code':issue_code(db,901)},headers=headers).status_code==403
            response = client.post('/api/web/miniapp-session', headers={**headers, 'Authorization': 'tma ' + urlencode(fields)})
        assert response.status_code == 200, response.text
        assert client.get('/api/me').status_code == 200
        # A Mini App may have its own HTTPS host, distinct from the website.
        with monkeypatch.context() as separate_website:
            separate_website.setenv('SONAR_WEB_ORIGIN','https://website-only.example')
            separate=client.post('/api/web/miniapp-session',headers={**headers,'Authorization':'tma '+urlencode(fields)})
            assert separate.status_code==200,separate.text
            assert client.post('/api/web/miniapp-session',headers={'Origin':'https://untrusted.example','Authorization':'tma '+urlencode(fields)}).status_code==403
            assert client.post('/api/config-alerts',json={'notify_score':True},headers={**headers,'X-CSRF-Token':separate.json()['csrf']}).status_code==200
            assert client.post('/api/web/login',json={'code':issue_code(db,901)},headers=headers).status_code==403
        from pro_pdf import generate_pdf
        pdf = generate_pdf(901)
        assert pdf.startswith(b'%PDF-') and len(pdf) > 1000
    # Closing a web event loop must not shut down the process-wide bot pool.
    from runtime import SHARED_EXECUTOR
    assert SHARED_EXECUTOR.submit(lambda: 42).result(timeout=5) == 42


def test_server_alert_preferences_upgrade_existing_installation(isolated_database, monkeypatch):
    import schema_migrations
    from pro_store import ProStore

    db, _ = isolated_database
    registry = schema_migrations._registry()
    with monkeypatch.context() as previous_release:
        previous_release.setattr(schema_migrations, '_registry', lambda: tuple(entry for entry in registry if entry[0]<=22))
        schema_migrations.run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Existing owner')")
    db.execute("INSERT INTO pro_preferences(owner_id,daily_digest) VALUES(901,TRUE)")
    sid = db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'Existing host','127.0.0.1') RETURNING id",
                     fetch='one')['id']

    assert schema_migrations.run_startup_migrations(db) == ['server_alert_preferences','config_observation_reliability','financial_event_dates','scoped_config_identity','workspace_plan_entitlement','agent_install_grants','server_resource_thresholds','heartbeat_state','path_quality','service_dns_state','icmp_policy','config_speed_state','regional_dns','fleet_maintenance_and_ping','server_cleanup']
    store = ProStore(db)
    preferences = store.preferences(901)
    assert preferences['daily_digest'] and preferences['notify_server_down']
    assert preferences['notify_server_recovery'] and preferences['server_failure_threshold'] is None
    assert store.record_server_observation(901, sid, False, 1, 'Existing host') == ('failure', 1)
    store.set_preference(901, 901, 'server_failure_threshold', 2)
    assert schema_migrations.run_startup_migrations(db) == []
    assert store.preferences(901)['server_failure_threshold'] == 2


def test_server_alert_switches_are_independent_and_apply_to_queued_events(isolated_database):
    import asyncio
    from types import SimpleNamespace

    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    from service_jobs import flush_notifications

    db, _ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Alerts')")
    sid = db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'Edge','127.0.0.1') RETURNING id",
                     fetch='one')['id']
    pro = ProStore(db)
    messages = []
    db.execute('''INSERT INTO channels(owner_id,name,chat_id,usage_type,categories)
                  VALUES(901,'Alerts',-901,'all',ARRAY['alerts'])''')

    async def send_message(**kwargs):
        messages.append(kwargs)

    context = SimpleNamespace(bot=SimpleNamespace(send_message=send_message))

    assert pro.preferences(901)['notify_server_down']
    with pytest.raises(ValueError):
        pro.set_preference(901,901,'server_failure_threshold',0)
    pro.set_preference(901,901,'server_failure_threshold',2)
    assert pro.record_server_observation(901,sid,False,3,'Edge','timeout') == (None,1)
    assert pro.record_server_observation(901,sid,False,3,'Edge','timeout') == ('failure',2)
    pro.set_preference(901,901,'server_failure_threshold',None)
    assert pro.record_server_observation(901,sid,False,2,'Edge','timeout') == (None,3)
    message = db.execute("SELECT message FROM pro_notification_outbox WHERE event_type='server_down'",
                         fetch='one')['message']
    assert f'سرور: Edge (#{sid})' in message and 'timeout' in message
    pro.set_preference(901,901,'notify_server_down',False)
    asyncio.run(flush_notifications(context,pro))
    assert not messages
    assert db.execute("SELECT skipped_at FROM pro_notification_outbox WHERE event_type='server_down'",
                      fetch='one')['skipped_at'] is not None
    assert pro.record_server_observation(901,sid,True,2,'Edge') == ('recovery',0)
    asyncio.run(flush_notifications(context,pro))
    assert len(messages) == 1
    assert messages[0]['chat_id'] == -901
    assert 'اتصال سرور دوباره برقرار شد' in messages[0]['text']

    pro.set_preference(901,901,'notify_server_recovery',False)
    assert pro.record_server_observation(901,sid,False,1,'Edge') == ('failure',1)
    assert pro.record_server_observation(901,sid,True,1,'Edge') == ('recovery',0)
    assert db.execute('SELECT COUNT(*) n FROM pro_notification_outbox',fetch='one')['n'] == 2


def test_web_observations_share_server_alert_state_and_respect_quota(isolated_database, monkeypatch):
    import asyncio
    from psycopg2.extras import Json
    from notification_api import claim_sample
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    from server_stats import StatsManager
    from web_reporting import observation_worker

    db, _ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Audit owner')")
    sid, excess = [db.execute("""INSERT INTO servers(owner_id,name,ip,port,username)
                                 VALUES(901,%s,%s,22,'fixture') RETURNING id""",
                              (name,ip),fetch='one')['id']
                   for name,ip in [('Within quota','192.0.2.1'),('Over quota','192.0.2.2')]]
    db.execute("""INSERT INTO sonar_subscriptions(user_id,snapshot,expires_at)
                  VALUES(901,%s,NOW()+INTERVAL '1 day')""",
               (Json({'limits':{'servers':1}}),))
    ProStore(db).set_preference(901,901,'server_failure_threshold',2)
    assert not claim_sample(db, excess)

    async def take_sample(status, expected):
        stop = asyncio.Event()

        async def probe(ip, *args, **kwargs):
            assert ip == '192.0.2.1'
            stop.set()
            return {'status':status,'error':'Fixture sample'} if status!='Online' else {'status':status,'cpu':3}

        monkeypatch.setattr(StatsManager,'check_full_stats',probe)
        db.execute("""UPDATE servers SET next_observation_at=NOW()-INTERVAL '1 second',
                      last_checked_at=NOW()-INTERVAL '2 minutes' WHERE id=%s""",(sid,))
        db.execute("UPDATE sonar_server_sample_leases SET expires_at=NOW()-INTERVAL '1 second' WHERE server_id=%s",(sid,))
        await asyncio.wait_for(observation_worker(db,stop),3)
        assert not claim_sample(db,sid)
        assert db.execute('SELECT last_status FROM servers WHERE id=%s',(sid,),fetch='one')['last_status']==status
        assert [row['event_type'] for row in db.execute(
            'SELECT event_type FROM pro_notification_outbox ORDER BY id',fetch='all')]==expected

    async def run():
        await take_sample('Offline',[])
        await take_sample('Unknown',[])
        await take_sample('Offline',[])
        await take_sample('Offline',['server_down'])
        await take_sample('Unknown',['server_down'])
        await take_sample('Online',['server_down','recovery'])

    asyncio.run(run())


def test_config_alerts_consume_a_late_commit_once(isolated_database):
    import psycopg2
    from config_alerts import consume_metrics
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations

    db,cfg = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Audit owner')")
    old,new = [db.execute("INSERT INTO tunnel_configs(owner_id,name,type,link) VALUES(901,%s,'single',%s) RETURNING id",
                          (name,f'vless://{name}'),fetch='one')['id'] for name in ('late','first')]
    with psycopg2.connect(**cfg) as pending, pending.cursor() as cur:
        cur.execute("INSERT INTO pro_metrics(owner_id,config_id,region,ok) VALUES(901,%s,'fixture',FALSE)",(old,))
        assert ProStore(db).record_metric(901,new,'fixture',True,25,0)
        assert consume_metrics(db)==1
        assert not db.execute('SELECT 1 FROM config_alert_state WHERE config_id=%s',(old,),fetch='one')
    assert consume_metrics(db)==1
    assert db.execute('SELECT failures FROM config_alert_state WHERE config_id=%s',(old,),fetch='one')['failures']==1
    assert consume_metrics(db)==0


@pytest.mark.parametrize('runner',['multi','scheduled','legacy'])
def test_link_edit_invalidates_alerts_rankings_and_inflight_probe(isolated_database, monkeypatch, runner):
    import asyncio
    import config_alerts
    import monitor_fleet
    import pro_jobs
    from config_alerts import consume_metrics, delivery_policy
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    from tunnel_logic import tunnel_manager

    db,_ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Audit owner')")
    cfg=db.execute("""INSERT INTO tunnel_configs(owner_id,name,type,link)
                      VALUES(901,'Fixture','single','vless://original') RETURNING id,name,link,config_revision""",fetch='one')
    cid=cfg['id']
    pro=ProStore(db)
    monkeypatch.setattr(pro_jobs,'store',pro)
    good={'status':'OK','ping':30,'jitter':0}
    for _ in range(2):
        pro_jobs._record(901,cid,'fixture',{'status':'Fail'},pro,cfg['config_revision'])
    assert consume_metrics(db)==2
    event=db.execute("SELECT event_key FROM pro_notification_outbox WHERE event_type='config_down'",fetch='one')
    assert delivery_policy(db,901,'config_down',event['event_key'])[0]
    pro_jobs._record(901,cid,'fixture',good,pro,cfg['config_revision'])
    assert pro.rankings(901)[0]['score']==100

    async def change(*args, **kwargs):
        db.execute("UPDATE tunnel_configs SET link='vless://replacement' WHERE id=%s",(cid,))
        return True,good

    async def run():
        monkeypatch.setattr(tunnel_manager,'_test_via_ws',change)
        monitor={'id':1,'location_type':'ir'}
        if runner=='multi':
            await pro_jobs._do_probe(901,cfg,monitor,asyncio.Semaphore(1),asyncio.Semaphore(1))
        elif runner=='scheduled':
            monkeypatch.setattr(monitor_fleet,'select_monitor_row',lambda *args:monitor)
            config_alerts.save_settings(pro,901,901,config_alerts.AlertSettings(scheduled=True).model_dump())
            await config_alerts.scheduled_config_probe_job(None)
        else:
            from tunnel_logic import TunnelLogic
            legacy=TunnelLogic()
            legacy.db=db
            monkeypatch.setattr(legacy,'_test_via_ws',change)
            lines, healthy, failed = await legacy.process_singles_async([cfg],monitor,uid=901)
            assert 'کانفیگ هنگام سنجش تغییر کرد' in lines[0] and healthy==failed==0

    asyncio.run(run())
    ranking=pro.rankings(901)[0]
    assert ranking['status']=='Unknown' and ranking['score'] is None and ranking['ping'] is None
    assert not delivery_policy(db,901,'config_down',event['event_key'])[0]
    assert consume_metrics(db)==(0 if runner=='scheduled' else 1)
    assert db.execute('SELECT COUNT(*) n FROM pro_metrics WHERE config_id=%s',(cid,),fetch='one')['n']==3
    pro_jobs._record(901,cid,'fixture',good,pro,cfg['config_revision']+1)
    assert consume_metrics(db)==1
    assert pro.rankings(901)[0]['score']==100
    assert not db.execute("SELECT 1 FROM pro_notification_outbox WHERE event_type='config_recovery'",fetch='one')


def test_config_alert_transitions_and_delivery_controls(isolated_database,monkeypatch):
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    from config_alerts import AlertSettings,save_settings,consume_metrics,delivery_policy,claim_scheduled,report_due
    db,config=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Alerts'),(902,'Other')")
    cid=db.execute("INSERT INTO tunnel_configs(owner_id,type,name,link) VALUES(901,'single','WG egress','vless://private-test-link') RETURNING id",fetch='one')['id']
    other=db.execute("INSERT INTO tunnel_configs(owner_id,type,name,link) VALUES(902,'single','Other','vless://other-private') RETURNING id",fetch='one')['id']
    pro=ProStore(db)
    values=AlertSettings(notify_score=True,scheduled=True,report_enabled=True).model_dump()
    save_settings(pro,901,901,values)
    with pytest.raises(PermissionError):save_settings(pro,902,901,values)
    with pytest.raises(PermissionError):save_settings(pro,901,901,dict(values,muted_config_ids=[other]))
    def metric(ok,ping=None,jitter=None):
        pro.record_metric(901,cid,'Iran test node',ok,ping,jitter)
        consume_metrics(db)
    metric(False)
    assert db.execute('SELECT COUNT(*) n FROM pro_notification_outbox',fetch='one')['n']==0
    metric(False);metric(False);metric(True,80,3);metric(True,80,3)
    events=db.execute('SELECT event_type,event_key,message FROM pro_notification_outbox ORDER BY id',fetch='all')
    assert [row['event_type'] for row in events]==['config_down','config_recovery']
    assert all('private-test-link' not in row['message'] for row in events)
    assert 'قطعی کانفیگ در نقطه سنجش' in events[0]['message']
    assert f'کانفیگ: WG egress (#{cid})' in events[0]['message']
    assert consume_metrics(db)==0
    # Exercise the actual persistent dispatcher with a synthetic Telegram sink.
    import asyncio
    from types import SimpleNamespace
    from service_jobs import flush_notifications
    messages=[]
    async def send_message(**kwargs):messages.append(kwargs)
    context=SimpleNamespace(bot=SimpleNamespace(send_message=send_message))
    asyncio.run(flush_notifications(context,pro))
    assert len(messages)==2
    assert all(message['chat_id']==901 for message in messages)
    # An accumulated quality drop produces one score alert, then respects cooldown.
    db.execute("UPDATE config_alert_state SET last_score_at=NOW()-INTERVAL '1 hour'")
    metric(True,1200,200);metric(True,80,1)
    assert db.execute("SELECT COUNT(*) n FROM pro_notification_outbox WHERE event_type='config_score'",fetch='one')['n']==1
    assert delivery_policy(db,901,'config_down',events[0]['event_key'])[0]
    save_settings(pro,901,901,dict(values,muted_config_ids=[cid]))
    assert not delivery_policy(db,901,'config_down',events[0]['event_key'])[0]
    save_settings(pro,901,901,dict(values,enabled=False))
    assert not delivery_policy(db,901,'config_recovery',events[1]['event_key'])[0]
    asyncio.run(flush_notifications(context,pro))
    assert len(messages)==2
    assert db.execute("SELECT skipped_at FROM pro_notification_outbox WHERE event_type='config_score'",fetch='one')['skipped_at'] is not None
    assert claim_scheduled(db)==[]
    from datetime import datetime,timezone
    import pro_jobs
    class FrozenDate:
        @staticmethod
        def now(zone):return datetime(2026,11,5,8,0,tzinfo=timezone.utc).astimezone(zone)
    save_settings(pro,901,901,dict(values,quiet_start=10,quiet_end=12))
    with monkeypatch.context() as clock:
        clock.setattr(pro_jobs,'datetime',FrozenDate)
        assert delivery_policy(db,901,'config_down',events[0]['event_key'])==(True,True)
    save_settings(pro,901,901,values)
    assert len(claim_scheduled(db))==1 and claim_scheduled(db)==[]
    report_due(db);report_due(db)
    assert db.execute("SELECT COUNT(*) n FROM pro_notification_outbox WHERE event_type='config_report'",fetch='one')['n']==1


def test_config_alert_failure_rolls_back_cursor_and_transition(isolated_database,monkeypatch):
    import config_alerts
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id) VALUES(901)")
    cid=db.execute("INSERT INTO tunnel_configs(owner_id,type,name,link) VALUES(901,'single','Atomic','vless://atomic') RETURNING id",fetch='one')['id']
    pro=ProStore(db)
    pro.record_metric(901,cid,'default',False)
    config_alerts.consume_metrics(db)
    cursor=db.execute("SELECT last_id FROM pro_job_cursors WHERE name='config_alert_metrics'",fetch='one')['last_id']
    pro.record_metric(901,cid,'default',False)
    def unavailable(*args):raise RuntimeError('injected outbox write failure')
    with monkeypatch.context() as patch:
        patch.setattr(config_alerts,'_enqueue',unavailable)
        with pytest.raises(RuntimeError,match='injected'):config_alerts.consume_metrics(db)
    assert db.execute("SELECT last_id FROM pro_job_cursors WHERE name='config_alert_metrics'",fetch='one')['last_id']==cursor
    assert db.execute('SELECT failures FROM config_alert_state WHERE config_id=%s',(cid,),fetch='one')['failures']==1
    assert config_alerts.consume_metrics(db)==1
    assert db.execute('SELECT COUNT(*) n FROM pro_notification_outbox',fetch='one')['n']==1


def test_probe_snapshot_updates_counts_and_unknown_does_not_mark_down(isolated_database,monkeypatch):
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    import pro_jobs
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute('INSERT INTO users(user_id) VALUES(901)')
    cid=db.execute("INSERT INTO tunnel_configs(owner_id,type,name,link,last_status) VALUES(901,'single','WG path','vless://test-only','Fail') RETURNING id",fetch='one')['id']
    pro=ProStore(db)
    monkeypatch.setattr(pro_jobs,'store',pro)
    pro_jobs._record(901,cid,'scheduled:1',{'status':'OK','ping':80,'jitter':3})
    assert pro.summary(901)['configs']['healthy']==1
    assert db.execute('SELECT COUNT(*) n FROM pro_metrics',fetch='one')['n']==1
    pro_jobs._record(902,cid,'scheduled:1',{'status':'Fail'})
    assert pro.summary(901)['configs']['healthy']==1
    assert db.execute('SELECT COUNT(*) n FROM pro_metrics',fetch='one')['n']==1
    pro_jobs._record(901,cid,'scheduled:1',{'status':'Unknown','msg':'XRAY_NOT_READY'})
    assert pro.summary(901)['configs']['healthy']==1
    assert db.execute('SELECT COUNT(*) n FROM pro_metrics',fetch='one')['n']==1
    pro_jobs._record(901,cid,'scheduled:1',{'status':'Fail','error_code':'TIMEOUT'})
    assert pro.summary(901)['configs']['healthy']==1
    assert db.execute('SELECT COUNT(*) n FROM pro_metrics',fetch='one')['n']==1
    pro_jobs._record(901,cid,'scheduled:1',{'status':'OK','ping':80})
    pro_jobs._record(901,cid,'scheduled:1',{'status':'OK','ping':float('nan'),'jitter':0})
    assert db.execute('SELECT COUNT(*) n FROM pro_metrics',fetch='one')['n']==1
    pro_jobs._record(901,cid,'scheduled:1',{'status':'Fail'})
    assert pro.summary(901)['configs']['healthy']==0


def test_bot_alert_controls_and_guide_role_boundary(isolated_database,monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    import pro_handlers
    import config_alert_bot
    import v6_ui
    from config_alerts import settings
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute('INSERT INTO users(user_id) VALUES(901),(902)')
    db.execute("INSERT INTO pro_team(owner_id,member_id,role) VALUES(901,902,'viewer')")
    monkeypatch.setattr(pro_handlers,'store',ProStore(db))
    monkeypatch.setattr(v6_ui,'SUPER_ADMIN_ID',901)
    edits=[];answers=[]
    async def edit_message_text(text,**kwargs):edits.append((text,kwargs))
    async def answer(*args,**kwargs):answers.append((args,kwargs))
    query=SimpleNamespace(data='ca_home',edit_message_text=edit_message_text,answer=answer)
    update=SimpleNamespace(effective_user=SimpleNamespace(id=901),callback_query=query)
    context=SimpleNamespace(user_data={'pro_workspace':901})
    async def run():
        await config_alert_bot.menu(update,context)
        assert 'مرکز اعلان کانفیگ' in edits[-1][0]
        query.data='ca_toggle_notify_score'
        await config_alert_bot.menu(update,context)
        assert settings(db,901)['notify_score'] is True
        update.effective_user.id=902
        await config_alert_bot.menu(update,context)
        assert settings(db,901)['notify_score'] is True
        before=len(edits)
        query.data='v6_lesson_admin-fleet_0'
        await v6_ui.guide_lesson(update,context)
        assert len(edits)==before and answers[-1][1]['show_alert'] is True
        query.data='v6_lesson_configs_0'
        await v6_ui.guide_lesson(update,context)
        assert 'کانفیگ' in edits[-1][0]
    asyncio.run(run())


def test_reporting_windows_exports_and_owner_boundary(isolated_database):
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    from web_reporting import server_history
    db,_=isolated_database;run_startup_migrations(db)
    db.execute('INSERT INTO users(user_id) VALUES(901),(902)')
    sid=db.execute("INSERT INTO servers(owner_id,name) VALUES(901,'report') RETURNING id",fetch='one')['id']
    db.execute("INSERT INTO server_stats(server_id,cpu,ram,created_at) VALUES(%s,25,50,NOW()),(%s,60,75,NOW()-INTERVAL '36 hours')",(sid,sid))
    pro=ProStore(db)
    assert len(server_history(pro,901,sid,1)['samples'])==1
    assert len(server_history(pro,901,sid,48)['samples'])==2
    current=server_history(pro,901,sid,1)['latest']
    assert current['cpu']==25 and current['ram']==50
    assert current['time'].endswith('+00:00')
    # Two observations inside one bucket: the graph averages them, while the
    # current gauge must keep the exact newest percentage (including zero).
    db.execute('INSERT INTO server_stats(server_id,cpu,ram,disk,created_at) VALUES(%s,0,42.6,13.6,NOW()+INTERVAL \'1 second\')',(sid,))
    result=server_history(pro,901,sid,1)
    assert result['latest']['cpu']==0
    assert result['latest']['ram']==42.6 and result['latest']['disk']==13.6
    with pytest.raises(PermissionError):server_history(pro,902,sid,48)
    with pytest.raises(ValueError):server_history(pro,901,sid,2)


def test_web_login_retention_codes_and_success_reservations(isolated_database):
    from schema_migrations import run_startup_migrations
    from web_login import issue_code,redeem,allow_login_attempt,release_login_attempt
    db,_=isolated_database;run_startup_migrations(db)
    first,second=issue_code(db,901),issue_code(db,901)
    assert redeem(db,first)[0]==901 and redeem(db,second)[0]==901
    client='a'*64
    db.execute("INSERT INTO sonar_web_login_attempts(client_hash,attempts,window_started) VALUES(%s,4,NOW()-INTERVAL '2 days')",('b'*64,))
    for _ in range(15):
        assert allow_login_attempt(db,client)
        release_login_attempt(db,client)
    assert db.execute('SELECT attempts FROM sonar_web_login_attempts WHERE client_hash=%s',(client,),fetch='one')['attempts']==0
    assert not db.execute('SELECT client_hash FROM sonar_web_login_attempts WHERE client_hash=%s',('b'*64,),fetch='one')
    for _ in range(10):assert allow_login_attempt(db,client)
    assert not allow_login_attempt(db,client)
    # A timestamp near the old fixed-window boundary cannot reset the budget.
    db.execute("UPDATE sonar_web_login_attempts SET window_started=NOW()-INTERVAL '14 minutes' WHERE client_hash=%s",(client,))
    assert not allow_login_attempt(db,client)
    codes=[issue_code(db,902) for _ in range(5)]
    assert redeem(db,codes[0]) is None
    assert all(redeem(db,code)[0]==902 for code in codes[-3:])
    indexes={row['indexname'] for row in db.execute("SELECT indexname FROM pg_indexes WHERE tablename LIKE 'sonar_web_%'",fetch='all')}
    assert 'sonar_web_sessions_expiry_idx' in indexes and 'sonar_web_attempts_window_idx' in indexes


def test_bot_instance_lease_excludes_duplicate_token_and_releases(isolated_database):
    from runtime import bot_instance_lock
    db,_=isolated_database
    with bot_instance_lock(db,'synthetic-poller-token'):
        with pytest.raises(RuntimeError,match='BOT_INSTANCE_ALREADY_RUNNING'):
            with bot_instance_lock(db,'synthetic-poller-token'):pass
        with bot_instance_lock(db,'synthetic-other-token'):pass
    with bot_instance_lock(db,'synthetic-poller-token'):pass


def test_csrf_read_is_stable_across_tabs_and_preserves_issued_proof(isolated_database, monkeypatch):
    from fastapi.testclient import TestClient
    from schema_migrations import run_startup_migrations
    from web_login import create_session, digest
    import pro_portal
    db, _ = isolated_database
    run_startup_migrations(db)
    monkeypatch.setattr(pro_portal.store, 'db', db)
    monkeypatch.setattr(db, 'check_access', lambda uid: (True, ''))
    monkeypatch.setattr(db, 'workspace_owner', lambda uid: uid)
    monkeypatch.setattr(pro_portal.store, 'set_preference', lambda *args: None)
    monkeypatch.setenv('SONAR_WEB_ORIGIN', 'https://testserver')
    session, issued = create_session(db, 901)
    client = TestClient(pro_portal.app, base_url='https://testserver')
    client.cookies.set('sonar_web_session', session)
    before = db.execute('SELECT csrf_hash FROM sonar_web_sessions WHERE token_hash=%s', (digest(session),), fetch='one')
    first = client.get('/api/web/csrf').json()['csrf']
    second = client.get('/api/web/csrf').json()['csrf']
    assert first == second and first != session
    after = db.execute('SELECT csrf_hash FROM sonar_web_sessions WHERE token_hash=%s', (digest(session),), fetch='one')
    assert after == before
    for proof in (issued, first, second):
        response = client.post('/api/preferences', json={'key': 'daily_digest', 'value': True},
                               headers={'Origin': 'https://testserver', 'X-CSRF-Token': proof})
        assert response.status_code == 200, response.text
    for proof in ('', 'x' * 64, session):
        assert client.post('/api/preferences', json={'key': 'daily_digest', 'value': True},
                           headers={'Origin': 'https://testserver', 'X-CSRF-Token': proof}).status_code == 403
    assert client.post('/api/web/logout', headers={'Origin': 'https://testserver', 'X-CSRF-Token': first}).status_code == 200
    assert client.get('/api/web/csrf').status_code == 401


def test_statistics_tehran_labels_do_not_depend_on_database_timezone(isolated_database, monkeypatch):
    from datetime import datetime, timezone
    db, _ = isolated_database
    sid = db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'timezone test','192.0.2.1') RETURNING id", fetch='one')['id']
    moment = datetime.now(timezone.utc).replace(minute=15, second=0, microsecond=0)
    db.execute('INSERT INTO server_stats(server_id,cpu,created_at) VALUES(%s,20,%s)', (sid, moment.replace(tzinfo=None)))
    def in_timezone(zone):
        def execute(query, params, fetch):
            with db.get_connection() as (_, cur):
                cur.execute("SELECT set_config('TimeZone',%s,true)", (zone,))
                cur.execute(query, params)
                return cur.fetchall()
        monkeypatch.setattr(db, 'execute', execute)
        return db.get_server_stats(sid)[0]['time_str']
    from zoneinfo import ZoneInfo
    expected = moment.astimezone(ZoneInfo('Asia/Tehran')).strftime('%H:%M')
    assert in_timezone('UTC') == expected
    assert in_timezone('America/New_York') == expected


@pytest.mark.parametrize('full_startup',[False,True],ids=['web-login-only','full-startup'])
def test_web_sessions_from_completely_empty_database(isolated_database,full_startup):
    from web_login import install_schema,create_session,issue_code,redeem,identify,touch_session,logout,digest
    from schema_migrations import run_startup_migrations
    db,config=isolated_database
    # This fixture created a random disposable DB. Remove even the automatic
    # core schema so neither case can inherit columns from account controls.
    assert config['dbname'].startswith('sonar_review_')
    db.execute('DROP SCHEMA public CASCADE; CREATE SCHEMA public')
    assert db.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema='public'",fetch='one')['n']==0
    if full_startup:
        db.init_db()
        assert 'web_session_columns' in run_startup_migrations(db)
        assert run_startup_migrations(db)==[]
    else:
        install_schema(db)
        install_schema(db)
        assert db.execute("SELECT to_regclass('sonar_schema_migrations') AS ledger",fetch='one')['ledger'] is None
    session,csrf=create_session(db,901)
    assert identify(db,session)=={'user_id':901,'csrf_hash':digest(csrf)}
    before=db.execute('SELECT elevated_at,last_seen_at FROM sonar_web_sessions WHERE token_hash=%s',(digest(session),),fetch='one')
    assert before['elevated_at'] is not None and before['last_seen_at'] is not None
    db.execute("UPDATE sonar_web_sessions SET last_seen_at=NOW()-INTERVAL '2 minutes' WHERE token_hash=%s",(digest(session),))
    touch_session(db,session)
    after=db.execute('SELECT last_seen_at FROM sonar_web_sessions WHERE token_hash=%s',(digest(session),),fetch='one')
    assert after['last_seen_at']>=before['last_seen_at']
    code=issue_code(db,902)
    uid,second,second_csrf=redeem(db,code)
    assert uid==902 and identify(db,second)['csrf_hash']==digest(second_csrf)
    assert redeem(db,code) is None
    logout(db,session)
    assert identify(db,session) is None
    db.execute("UPDATE sonar_web_sessions SET last_seen_at=NOW()-INTERVAL '31 minutes' WHERE token_hash=%s",(digest(second),))
    touch_session(db,second)
    assert identify(db,second) is None


def test_session_column_migration_repairs_legacy_table_without_elevating_sessions(isolated_database):
    from schema_migrations import run_startup_migrations
    from web_login import create_session,digest,identify,install_session_schema
    db,_=isolated_database
    run_startup_migrations(db)
    session,_=create_session(db,901)
    before=db.execute('SELECT token_hash,user_id,csrf_hash,created_at,expires_at,revoked_at FROM sonar_web_sessions',fetch='one')
    # Reproduce a deployed table missing the columns, with earlier ledger
    # entries already applied: only the new migration can repair this state.
    db.execute('ALTER TABLE sonar_web_sessions DROP COLUMN elevated_at, DROP COLUMN last_seen_at')
    db.execute('DELETE FROM sonar_schema_migrations WHERE version=20')
    assert run_startup_migrations(db)==['web_session_columns']
    after=db.execute('SELECT token_hash,user_id,csrf_hash,created_at,expires_at,revoked_at FROM sonar_web_sessions',fetch='one')
    assert after==before
    row=db.execute('SELECT elevated_at,last_seen_at FROM sonar_web_sessions WHERE token_hash=%s',(digest(session),),fetch='one')
    assert row['elevated_at'] is None and row['last_seen_at'] is not None
    assert identify(db,session)['user_id']==901
    install_session_schema(db)
    assert run_startup_migrations(db)==[]
    assert db.execute('SELECT elevated_at,last_seen_at FROM sonar_web_sessions WHERE token_hash=%s',(digest(session),),fetch='one')==row


@pytest.mark.parametrize('kind',['server','config'])
def test_resource_totals_survive_empty_pages_with_identical_filters(isolated_database,monkeypatch,kind):
    from fastapi.testclient import TestClient
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    from web_login import create_session
    import pro_portal
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Owner'),(902,'Other workspace')")
    ids=[]
    for name in ('alpha1','alpha2','beta3','beta4','literal%_5','plain6'):
        if kind=='server':
            row=db.execute('INSERT INTO servers(owner_id,name,ip) VALUES(901,%s,%s) RETURNING id',
                (name,'192.0.2.'+str(len(ids)+1)),fetch='one')
        else:
            row=db.execute("INSERT INTO tunnel_configs(owner_id,name,type,link) VALUES(901,%s,'single',%s) RETURNING id",(name,'synthetic:'+name),fetch='one')
        ids.append(row['id'])
    if kind=='server':
        db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(902,'alpha other','192.0.2.99')")
        db.execute("UPDATE servers SET last_cpu=0,last_ram=34.5,last_disk=90,last_agent_status='Online',last_checked_at=NOW() WHERE id=%s",(ids[0],))
    else:
        db.execute("INSERT INTO tunnel_configs(owner_id,name,type,link) VALUES(902,'alpha other','single','synthetic'),(901,'alpha excluded','unsupported','synthetic')")
    for index in (0,1,3):
        db.execute('INSERT INTO pro_favorites(owner_id,resource_type,resource_id) VALUES(901,%s,%s)',(kind,ids[index]))
    for index in (0,1,2):
        db.execute("INSERT INTO pro_tags(owner_id,resource_type,resource_id,tag) VALUES(901,%s,%s,'blue')",(kind,ids[index]))
    pro=ProStore(db)
    cases=[({},6),({'term':'alpha'},2),({'favorites':True},3),({'tag':'blue'},3),
           ({'term':'alpha','favorites':True,'tag':'blue'},2),({'term':'literal%_'},1),({'tag':'missing'},0)]
    monkeypatch.setattr(pro_portal.store,'db',db)
    session,_=create_session(db,901)
    client=TestClient(pro_portal.app,base_url='https://testserver')
    client.cookies.set('sonar_web_session',session)
    try:
        for filters,expected in cases:
            first,total=pro.list_resources(901,kind,page=1,per_page=2,include_total=True,**filters)
            assert total==expected
            assert len(first)==min(2,expected)
            assert all('_total' not in row for row in first)
            assert pro.list_resources(901,kind,page=1,per_page=2,**filters)==first
            empty,total=pro.list_resources(901,kind,page=10000,per_page=2,include_total=True,**filters)
            assert empty==[] and total==expected
            params={'page':10000,'per_page':2,**filters}
            if 'term' in params:params['q']=params.pop('term')
            response=client.get('/api/resources/'+kind,params=params)
            assert response.status_code==200,response.text
            assert response.json()==[] and response.headers['X-Total-Count']==str(expected)
        response=client.get('/api/resources/'+kind,params={'q':'#blue','page':10000})
        assert response.json()==[] and response.headers['X-Total-Count']=='3'
        assert client.get('/api/resources/'+kind,params={'owner':902}).status_code==403
        if kind=='server':
            listing=client.get('/api/resources/server',params={'per_page':50})
            card=next(row for row in listing.json() if row['id']==ids[0])
            assert card['last_cpu']==0 and card['last_ram']==34.5 and card['last_disk']==90
            assert card['last_agent_status']=='Online' and card['last_checked_at']
            assert not {'password','ssh_key','agent_token','telemetry'} & card.keys()
            db.execute("UPDATE servers SET last_cpu='NaN'::real,last_ram='Infinity'::real,last_disk=-1 WHERE id=%s",(ids[0],))
            listing=client.get('/api/resources/server',params={'per_page':50})
            assert listing.status_code==200
            card=next(row for row in listing.json() if row['id']==ids[0])
            assert all(card[key] is None for key in ('last_cpu','last_ram','last_disk'))
    finally:
        client.close()


def test_relay_order_atomic_conflicts_permissions_and_safe_evidence(isolated_database):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from fleet_api import make_router
    from schema_migrations import run_startup_migrations
    from pro_portal import guarded
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Admin'),(902,'Owner')")
    ids=[]
    for index in range(3):
        row=db.execute("INSERT INTO servers(owner_id,name,ip,location_type) VALUES(901,%s,%s,'ir') RETURNING id",
                       (f'Relay {index}',f'192.0.2.{index+10}'),fetch='one')
        ids.append(row['id'])
        db.execute('''INSERT INTO monitor_fleet_nodes(server_id,offered_by,approved_by,enabled,
            route_priority,last_probe_ok,last_probe_at,relay_ready,cpu_pct,latency_ms)
            VALUES(%s,901,901,TRUE,%s,FALSE,NOW()-INTERVAL '10 minutes',FALSE,%s,%s)''',
                   (row['id'],100+index,float('nan'),float('inf')))
    uid=901
    async def actor():return uid
    app=FastAPI();app.include_router(make_router(SimpleNamespace(db=db),actor,guarded,901))
    client=TestClient(app)
    payload={'server_ids':ids[::-1],'expected_priorities':[102,101,100]}
    uid=902
    assert client.post('/api/fleet/relays/order',json=payload).status_code==403
    assert client.post(f'/api/fleet/relays/{ids[0]}/priority',json={'priority':0}).status_code==403
    shared=client.get('/api/fleet/nodes').json()['nodes']
    assert len(shared)==3
    assert all(row['ip']=='shared agent' and row['owner_id'] is None
               and row['name']=='نود عمومی تأییدشده' and not row['owned_by_workspace'] for row in shared)
    assert all('agent_token' not in row and 'agent_cert_pem' not in row for row in shared)
    uid=901
    assert client.post('/api/fleet/relays/order',json={**payload,'server_ids':[ids[0]]*3}).status_code==422
    assert client.post('/api/fleet/relays/order',json={**payload,'server_ids':[0,*ids[1:]]}).status_code==422
    assert client.post('/api/fleet/relays/order',json={'server_ids':ids[:2],'expected_priorities':[100,101]}).status_code==409
    # A failure on the second row must roll back the first update too.
    db.execute('''CREATE FUNCTION reject_relay_priority() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF NEW.route_priority=1 THEN RAISE EXCEPTION 'injected ordering failure'; END IF;
        RETURN NEW; END $$''')
    db.execute('''CREATE TRIGGER reject_relay_priority BEFORE UPDATE ON monitor_fleet_nodes
        FOR EACH ROW EXECUTE FUNCTION reject_relay_priority()''')
    assert client.post('/api/fleet/relays/order',json=payload).status_code==500
    assert [r['route_priority'] for r in db.execute('SELECT route_priority FROM monitor_fleet_nodes ORDER BY server_id',fetch='all')]==[100,101,102]
    db.execute('DROP TRIGGER reject_relay_priority ON monitor_fleet_nodes')
    assert client.post('/api/fleet/relays/order',json=payload).status_code==200
    assert [r['server_id'] for r in db.execute('SELECT server_id FROM monitor_fleet_nodes ORDER BY route_priority',fetch='all')]==ids[::-1]
    assert client.post('/api/fleet/relays/order',json=payload).status_code==409
    from concurrent.futures import ThreadPoolExecutor
    attempts=[{'server_ids':ids,'expected_priorities':[2,1,0]},
              {'server_ids':[ids[1],ids[2],ids[0]],'expected_priorities':[1,0,2]}]
    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses=list(executor.map(lambda body:client.post('/api/fleet/relays/order',json=body).status_code,attempts))
    assert sorted(statuses)==[200,409]
    rows=client.get('/api/fleet/relays').json()
    assert rows['primary']=='central' and rows['fallback_order']==[]  # Reorder does not heal or enroll.
    assert rows['nodes'][0]['route_priority']==0
    assert all(row['cpu_pct'] is None and row['latency_ms'] is None for row in rows['nodes'])
    assert all('agent_token' not in row and 'agent_cert_pem' not in row for row in rows['nodes'])
    assert client.post(f'/api/fleet/relays/{ids[0]}/priority',json={'priority':1001}).status_code==422
    assert client.post(f'/api/fleet/relays/{ids[0]}/priority',json={'priority':0}).status_code==200


def test_operational_history_upgrade_and_recorded_incident_lifecycle(isolated_database,monkeypatch):
    import schema_migrations
    from pro_store import ProStore
    from operational_history import incident_detail,incident_page
    db,_=isolated_database
    registry=schema_migrations._registry
    monkeypatch.setattr(schema_migrations,'_registry',lambda:tuple(row for row in registry() if row[0]<21))
    schema_migrations.run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Admin'),(902,'Other')")
    sid=db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'History server','192.0.2.8') RETURNING id",fetch='one')['id']
    legacy=db.execute("INSERT INTO pro_incidents(owner_id,resource_type,resource_id,kind,title) VALUES(901,'server',%s,'legacy','Legacy') RETURNING id",(sid,),fetch='one')['id']
    monkeypatch.setattr(schema_migrations,'_registry',registry)
    assert schema_migrations.run_startup_migrations(db)==['operational_history','config_catalog','server_alert_preferences','config_observation_reliability','financial_event_dates','scoped_config_identity','workspace_plan_entitlement','agent_install_grants','server_resource_thresholds','heartbeat_state','path_quality','service_dns_state','icmp_policy','config_speed_state','regional_dns','fleet_maintenance_and_ping','server_cleanup']
    assert schema_migrations.run_startup_migrations(db)==[]
    store=ProStore(db)
    assert incident_detail(store,901,None,legacy)['events']==[]
    opened=store.incident(901,'server',sid,'failure','Recorded incident','critical')['id']
    store.incident(901,'server',sid,'failure','Recorded incident','critical')
    assert store.acknowledge(901,901,opened)
    store.incident(901,'server',sid,'failure','Recorded incident','critical',active=False)
    detail=incident_detail(store,901,None,opened)
    assert [row['event'] for row in detail['events']]==['opened','repeated','acknowledged','resolved']
    assert detail['events'][2]['actor_id']==901
    assert incident_detail(store,902,None,opened) is None
    rows,total=incident_page(store,901,None,'all','critical','server',sid,sort='severity',page=999)
    assert rows==[] and total==1
    rows,total=incident_page(store,901,None,'resolved',resource_id=sid,sort='oldest')
    assert total==1 and rows[0]['id']==opened
    rows,total=incident_page(store,902,None,'all')
    assert total==0 and rows==[]
    # The monitor's separate transactional writer is covered by the same trigger.
    store.record_server_observation(901,sid,False,1,'History server',notify=False)
    store.record_server_observation(901,sid,True,1,'History server',notify=False)
    observed=db.execute("SELECT id FROM pro_incidents WHERE kind='server_down'",fetch='one')['id']
    assert [row['event'] for row in incident_detail(store,901,None,observed)['events']]==['opened','resolved']
    # Log clearing must keep operational incidents and their lifecycle history.
    from log_management import LogStore
    LogStore(db,901).clear(901,'DELETE ALL LOGS')
    assert incident_detail(store,901,None,opened)['total']==4
    paged=store.incident(901,'server',sid,'paged','Paged history')['id']
    for _ in range(21):store.incident(901,'server',sid,'paged','Paged history')
    db.execute('INSERT INTO rs_incident_notes(incident_id,owner_id,actor_id,note) VALUES(%s,901,901,%s)',(paged,'password=never-disclose'))
    db.execute('INSERT INTO rs_incident_notes(incident_id,owner_id,actor_id,note) VALUES(%s,902,902,%s)',(paged,'foreign private note'))
    second=incident_detail(store,901,None,paged,page=2)
    assert second['total']==23 and len(second['events'])==3
    assert 'never-disclose' not in str(second) and 'foreign private note' not in str(second)


def test_ssh_evidence_separate_from_wss_and_failure_categories(isolated_database):
    from schema_migrations import run_startup_migrations
    from operational_history import check_ssh,ssh_select
    from pro_store import ProStore
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Admin'),(902,'Other')")
    server=dict(db.execute("INSERT INTO servers(owner_id,name,ip,last_agent_status) VALUES(901,'Independent SSH','192.0.2.9','Online') RETURNING *",fetch='one'))
    read=lambda:db.execute(f"SELECT {ssh_select('s')} FROM servers s WHERE id=%s",(server['id'],),fetch='one')
    assert read()['ssh'] is None and read()['ssh_last_success_at'] is None
    assert check_ssh(db,server,901,lambda:{'status':'Online'})['state']=='success'
    success=read()['ssh_last_success_at']
    for code,state in [('AUTH_FAILED','auth_failed'),('HOST_KEY_UNKNOWN','host_key_unknown'),('HOST_KEY_CHANGED','host_key_changed'),('SSH_TIMEOUT','network_failed'),('UNSAFE secret=never-store-this','unknown')]:
        result=check_ssh(db,server,901,lambda:{'status':'Offline','error':code+': private-detail'})
        assert result['state']==state
        assert read()['ssh']['state']==state and read()['ssh_last_success_at']==success
    rows=ProStore(db).list_resources(901,'server')
    assert rows[0]['ssh']['state']=='unknown' and rows[0]['last_agent_status']=='Online'
    assert 'never-store-this' not in str(read())
    assert not ProStore(db).list_resources(902,'server')
    assert check_ssh(db,server,901,lambda:{'status':'Offline','error':'SUDO_REQUIRED: synthetic'})['state']=='sudo_required'
    assert read()['ssh_last_success_at']>=success


def test_ssh_check_requires_technical_role_before_probe(isolated_database,monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    from web_operations import make_router
    from pro_portal import guarded
    import core,ssh_relay
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Owner'),(903,'Viewer')")
    db.execute("INSERT INTO pro_team(owner_id,member_id,role) VALUES(901,903,'viewer')")
    server=dict(db.execute("INSERT INTO servers(owner_id,name,ip,port,username,password) VALUES(901,'Role check','192.0.2.7',22,'fixture','synthetic') RETURNING *",fetch='one'))
    monkeypatch.setattr(db,'get_server_for_user',lambda *args:server)
    monkeypatch.setattr(ssh_relay,'eligible_relay_nodes',lambda *args,**kwargs:[])
    monkeypatch.setattr(core.sec,'decrypt',lambda value:'synthetic')
    calls=[]
    monkeypatch.setattr(core.ServerMonitor,'check_ssh_connection',lambda *args:calls.append(args) or {'status':'Online'})
    uid=903
    async def actor():return uid
    app=FastAPI();app.include_router(make_router(ProStore(db),actor,guarded,901));client=TestClient(app)
    assert client.post(f'/api/operations/server/{server["id"]}/check-ssh').status_code==403
    assert calls==[]
    assert db.execute('SELECT COUNT(*) n FROM server_ssh_checks',fetch='one')['n']==0
    uid=901
    assert client.post(f'/api/operations/server/{server["id"]}/check-ssh').status_code==200
    assert len(calls)==1


def test_config_catalog_filters_evidence_counts_and_safe_sorting(isolated_database):
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    from config_catalog import list_configs
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Owner'),(902,'Other')")
    ids={}
    for name,kind,link,status,ping,score in [
        ('healthy','single','vless://private-credential@192.0.2.1:443','OK',50,0),
        ('failed','sub_item','vmess://private-credential','Fail',0,0),
        ('untested','single','trojan://private-credential@192.0.2.2:443','Unknown',0,10),
        ('environment','single','ss://private-credential','OK',20,8),
        ('profile','json','{"outbounds":[]}','Unknown',0,10),
        ('source','sub_source','https://example.com/private-token','OK',0,10),
        ('unsupported','single','tuic://private-credential','Unknown',0,10)]:
        row=db.execute('''INSERT INTO tunnel_configs(owner_id,name,type,link,last_status,last_ping,quality_score)
            VALUES(901,%s,%s,%s,%s,%s,%s) RETURNING id''',('Catalog '+name,kind,link,status,ping,score),fetch='one');ids[name]=row['id']
        if status in ('OK','Fail') and kind!='sub_source':
            db.execute("INSERT INTO pro_metrics(owner_id,config_id,region,ok,ping,measured_at) VALUES(901,%s,'fixture',%s,%s,NOW()-INTERVAL '1 hour')",(row['id'],status=='OK',ping))
    db.execute("INSERT INTO tunnel_configs(owner_id,name,type,link) VALUES(902,'Catalog foreign','single','private-other')")
    db.execute("INSERT INTO sonar_config_probes(owner_id,actor_id,config_id,request_key,state,error_code,completed_at) VALUES(901,901,%s,'catalog-env','failed','MONITOR_NODE_UNAVAILABLE',NOW())",(ids['environment'],))
    pro=ProStore(db)
    rows,total,summary=list_configs(pro,901,term='Catalog')
    assert total==7 and summary['healthy']==1 and summary['failed']==1 and summary['unknown']==5
    assert summary['environment_error']==1 and summary['untested']==3
    by_id={row['id']:row for row in rows}
    assert by_id[ids['environment']]['health']=='environment_error' and by_id[ids['environment']]['last_ping'] is None
    assert by_id[ids['untested']]['quality_score'] is None
    assert all('link' not in row and 'private-credential' not in str(row) for row in rows)
    assert list_configs(pro,901,protocol='vless')[0][0]['id']==ids['healthy']
    assert list_configs(pro,901,config_type='json')[1]==1
    assert list_configs(pro,901,health='environment_error')[1]==1
    assert list_configs(pro,901,sort='latency')[0][0]['id']==ids['healthy']
    scored=list_configs(pro,901,sort='score')[0]
    assert {row['id'] for row in scored[:2]}=={ids['healthy'],ids['failed']}
    assert all(row['quality_score'] is None for row in scored[2:])
    for ident in (ids['healthy'],ids['failed']):db.execute("INSERT INTO pro_tags(owner_id,resource_type,resource_id,tag) VALUES(901,'config',%s,'blue')",(ident,))
    db.execute("INSERT INTO pro_favorites(owner_id,resource_type,resource_id) VALUES(901,'config',%s)",(ids['healthy'],))
    assert list_configs(pro,901,tag='blue',favorites=True)[1]==1
    empty,count,stats=list_configs(pro,901,health='healthy',page=999)
    assert empty==[] and count==stats['total']==stats['healthy']==1
    assert list_configs(pro,902,term='Catalog')[1]==1
    # A failed old job and successful old sample cannot describe an edited link.
    db.execute("UPDATE tunnel_configs SET link='ss://replacement-private' WHERE id=%s",(ids['environment'],))
    assert list_configs(pro,901,term='Catalog environment')[0][0]['health']=='untested'
    db.execute("INSERT INTO sonar_config_probes(owner_id,actor_id,config_id,request_key,state,error_code,completed_at) VALUES(901,901,%s,'catalog-new-env','failed','PROBE_UNAVAILABLE',clock_timestamp())",(ids['environment'],))
    assert list_configs(pro,901,term='Catalog environment')[0][0]['health']=='environment_error'
    from pro_jobs import _record
    _record(901,ids['environment'],'fixture',{'status':'OK','ping':20,'jitter':1},pro)
    assert list_configs(pro,901,term='Catalog environment')[0][0]['health']=='healthy'
    db.execute("INSERT INTO sonar_config_probes(owner_id,actor_id,config_id,request_key,state) VALUES(901,901,%s,'catalog-pending','pending')",(ids['healthy'],))
    pending=list_configs(pro,901,term='Catalog healthy')[0][0]
    assert pending['health']=='pending' and pending['quality_score'] is None
    db.execute("UPDATE tunnel_configs SET link='hy2://synthetic-private' WHERE id=%s",(ids['unsupported'],))
    assert list_configs(pro,901,protocol='hysteria2')[1]==1


def test_global_search_categories_scopes_sharing_and_no_secrets(isolated_database):
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    from global_search import search
    from types import SimpleNamespace
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Owner'),(902,'Other')")
    server=db.execute("INSERT INTO servers(owner_id,name,ip,password) VALUES(901,'Needle server','192.0.2.1','never-return-password') RETURNING id",fetch='one')['id']
    db.execute("INSERT INTO monitor_fleet_nodes(server_id,offered_by) VALUES(%s,901)",(server,))
    db.execute("INSERT INTO tunnel_configs(owner_id,name,type,link) VALUES(901,'Needle config','single','vless://never-return-link')")
    db.execute("INSERT INTO pro_services(owner_id,name,kind,target) VALUES(901,'Needle service','http','https://example.com/never-return-token')")
    db.execute("INSERT INTO pro_incidents(owner_id,resource_type,resource_id,kind,title) VALUES(901,'server',%s,'fixture','Needle incident')",(server,))
    foreign=db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(902,'Needle hidden','192.0.2.99') RETURNING id",fetch='one')['id']
    db.execute("INSERT INTO monitor_fleet_nodes(server_id,offered_by,approved_by,enabled) VALUES(%s,901,901,TRUE)",(foreign,))
    pro=ProStore(db);service=SimpleNamespace(billing=SimpleNamespace(admin_id=901,permissions=lambda actor:[]))
    found=search(pro,service,901,'Needle')
    assert {r['kind'] for r in found}=={'server','config','service','incident','agent'}
    assert 'Needle hidden' not in str(found) and 'never-return' not in str(found)
    assert all(r['href'].startswith('/') for r in found)
    assert search(pro,service,902,'Needle incident')==[]
    assert search(pro,service,901,'%')==[]
    assert search(pro,service,901,'نود عمومی')==[]  # Administrator offering someone else's server is not consent.
    db.execute('UPDATE monitor_fleet_nodes SET offered_by=902 WHERE server_id=%s',(foreign,))
    shared=search(pro,service,901,'نود عمومی')
    assert len(shared)==1 and shared[0]['name']=='نود عمومی تأییدشده'
    assert search(pro,service,901,'192.0.2.99')==[]
    db.execute('UPDATE monitor_fleet_nodes SET approved_by=902 WHERE server_id=%s',(foreign,))
    assert search(pro,service,901,'نود عمومی')==[]
    db.execute('UPDATE monitor_fleet_nodes SET approved_by=901,enabled=TRUE,admin_only=TRUE WHERE server_id=%s',(server,))
    assert search(pro,service,902,'نود عمومی')[0]['id']==server
    for n in range(12):db.execute('INSERT INTO servers(owner_id,name,ip) VALUES(901,%s,%s)',(f'Needle bounded {n}',f'192.0.3.{n+1}'))
    assert sum(row['kind']=='server' for row in search(pro,service,901,'Needle'))==10


def test_agent_observations_keep_ssh_state_and_last_success_independent(isolated_database):
    from schema_migrations import run_startup_migrations
    db, _ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Monitoring owner')")
    server = dict(db.execute("""INSERT INTO servers(owner_id,name,ip,last_status,agent_last_seen)
        VALUES(901,'Synthetic Agent','192.0.2.21','Online','2026-01-01 01:00:00') RETURNING *""", fetch='one'))
    sid = server['id']
    def state():
        return db.execute('SELECT last_status,last_agent_status,agent_last_seen,agent_last_log FROM servers WHERE id=%s',
                          (sid,), fetch='one')
    db.update_agent_state(sid, status='Offline', last_log='No TLS')
    assert state() == {'last_status':'Online', 'last_agent_status':'Offline',
                       'agent_last_seen':'2026-01-01 01:00:00', 'agent_last_log':'No TLS'}
    assert db.persist_server_observation(server, {'status':'Online','transport':'ssh',
          'agent_status':'Offline','agent_error':'Agent TLS missing','cpu':5,'ram':10})
    assert state()['agent_last_seen'] == '2026-01-01 01:00:00'
    assert state()['agent_last_log'] == 'Agent TLS missing'
    assert db.persist_server_observation(server, {'status':'Online','transport':'wss',
          'agent_status':'Online','cpu':5,'ram':10})
    seen = state()['agent_last_seen']
    assert seen != '2026-01-01 01:00:00' and state()['agent_last_log'] == 'OK'
    assert db.persist_server_observation(server, {'status':'Online','transport':'ssh',
          'agent_status':'Offline','agent_error':'timeout','cpu':5,'ram':10})
    assert state()['agent_last_seen'] == seen and state()['agent_last_log'] == 'timeout'


def test_enrolled_agent_port_cannot_be_changed_before_verified_repair(isolated_database):
    from schema_migrations import run_startup_migrations
    from user_errors import UserError
    db, _ = isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Monitoring owner')")
    row = db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port)
        VALUES(901,'Synthetic Agent','192.0.2.22',22,8080) RETURNING id""",fetch='one')
    sid = row['id']
    assert db.update_server_ws_port(sid,8081,901)
    # No credential material is used for this database-only enrollment gate.
    db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        VALUES('192.0.2.22',22,8081,'synthetic','synthetic')""")
    with pytest.raises(UserError):
        db.update_server_ws_port(sid,8082,901)
    assert db.execute('SELECT ws_port FROM servers WHERE id=%s',(sid,),fetch='one')['ws_port']==8081
    assert db.update_server_ws_port(sid,8081,901)


def test_fleet_consent_enrollment_health_and_revocation_real_sql(isolated_database):
    from schema_migrations import run_startup_migrations
    from monitor_fleet import (available_probe_nodes, available_relay_nodes, select_monitor_row,
                               claim_test_node, finish_test_node, probe_endpoint_allowed, offer, approve)
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute('INSERT INTO users(user_id) VALUES(901),(902),(903)')
    def make_node(n,owner,offered,approved,*,private=False,healthy=True,cert='fixture',token='fixture',enabled=True):
        ip=f'192.0.2.{n}'
        agent=db.execute('''INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
            VALUES(%s,22,8080,%s,%s) RETURNING id''',(ip,token,cert),fetch='one')['id']
        sid=db.execute('''INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id,location_type)
            VALUES(%s,%s,%s,22,8080,%s,'ir') RETURNING id''',(owner,f'fixture-{n}',ip,agent),fetch='one')['id']
        db.execute('''INSERT INTO monitor_fleet_nodes(server_id,offered_by,approved_by,enabled,admin_only,
            last_probe_ok,last_probe_at,latency_ms,cpu_pct,relay_ready)
            VALUES(%s,%s,%s,%s,%s,%s,NOW(),10,10,TRUE)''',(sid,offered,approved,enabled,private,healthy))
        return sid
    platform=make_node(10,901,901,901,private=True)
    shared=make_node(11,903,903,901)
    own=make_node(12,902,902,901,private=True)
    private=make_node(13,903,903,901,private=True)
    forged=make_node(14,903,901,901)
    bad_approval=make_node(15,903,903,902)
    no_tls=make_node(16,903,903,901,cert='')
    no_token=make_node(17,903,903,901,token='')
    unhealthy=make_node(18,903,903,901,healthy=False)
    stale=make_node(19,903,903,901)
    disabled=make_node(20,903,903,901,enabled=False)
    db.execute("UPDATE monitor_fleet_nodes SET last_probe_at=NOW()-INTERVAL '6 minutes' WHERE server_id=%s",(stale,))
    assert {r['id'] for r in available_probe_nodes(db,901,902)}=={platform,shared,own}
    assert {r['id'] for r in available_probe_nodes(db,901,901)}=={platform,shared}
    assert {r['id'] for r in available_relay_nodes(db,901,user_id=902)}=={platform,shared}
    for i in (10,11,12):assert probe_endpoint_allowed(db,901,902,f'192.0.2.{i}',8080)
    for i in range(13,21):assert not probe_endpoint_allowed(db,901,902,f'192.0.2.{i}',8080)
    assert select_monitor_row(db,902,901)['id'] in {platform,shared,own}
    lease=claim_test_node(db,902,901)
    assert lease['id'] in {platform,shared,own}
    assert finish_test_node(db,lease['id'],True,lease['lease_id'])
    with pytest.raises(PermissionError):approve(db,901,forged,True)
    offer(db,903,shared,False)
    assert not probe_endpoint_allowed(db,901,902,'192.0.2.11',8080)
    assert {r['id'] for r in available_relay_nodes(db,901,user_id=902)}=={platform}
    assert {r['id'] for r in available_probe_nodes(db,901,902)}=={platform,own}
    # Real SQL: when the only healthy permitted Agent is outside Iran,
    # regular users can still add/test configurations using the same pool.
    db.execute("UPDATE servers SET location_type='ext' WHERE id=%s",(platform,))
    db.execute("UPDATE monitor_fleet_nodes SET last_probe_ok=FALSE WHERE server_id=%s",(own,))
    assert select_monitor_row(db,902,901)['id']==platform
    assert select_monitor_row(db,901,901)['id']==platform
    lease=claim_test_node(db,902,901)
    assert lease['id']==platform
    assert finish_test_node(db,platform,True,lease['lease_id'])
    # Admin sees all registered servers; viewing cannot grant private access.
    from monitor_fleet import admin_fleet_inventory
    db.execute("DELETE FROM monitor_fleet_nodes WHERE server_id=%s",(platform,))
    inventory={r['id']:r for r in admin_fleet_inventory(db,901)}
    assert inventory[platform]['activation_allowed'] is True
    assert inventory[private]['activation_allowed'] is False
    assert inventory[no_tls]['activation_allowed'] is False
    assert approve(db,901,platform,True)==1
    with pytest.raises(PermissionError):approve(db,901,private,True)


def test_pending_single_registration_is_user_scoped_and_never_measured(isolated_database,monkeypatch):
    from bot_logic_mod import tunnels
    db,_=isolated_database
    db.execute('INSERT INTO users(user_id) VALUES(901),(902)')
    monkeypatch.setattr(tunnels,'db',db)
    link='vless://00000000-0000-4000-8000-000000000001@192.0.2.10:443'
    first=tunnels._register_pending_single(901,link)
    second=tunnels._register_pending_single(902,link)
    assert first and second and first['id']!=second['id']
    assert tunnels._register_pending_single(901,link) is None
    rows=db.execute('SELECT owner_id,last_status,last_ping,quality_score FROM tunnel_configs ORDER BY owner_id',fetch='all')
    assert [dict(r) for r in rows]==[
        {'owner_id':901,'last_status':'Pending','last_ping':None,'quality_score':0},
        {'owner_id':902,'last_status':'Pending','last_ping':None,'quality_score':0}]
    with pytest.raises(ValueError):tunnels._register_pending_single(901,'javascript:invalid')


def test_subscription_registration_repairs_legacy_global_link_identity(isolated_database):
    from schema_migrations import run_startup_migrations
    from tunnel_logic import TunnelLogic
    from user_errors import UserError
    db,_=isolated_database
    db.execute('INSERT INTO users(user_id) VALUES(901),(902)')
    # Emulate both known forms of a legacy global uniqueness rule, including
    # non-default names that the original core migration would not remove.
    db.execute('ALTER TABLE tunnel_configs ADD CONSTRAINT fixture_old_unique_url UNIQUE(link)')
    db.execute('CREATE UNIQUE INDEX fixture_legacy_global_url ON tunnel_configs(link)')
    db.execute('CREATE UNIQUE INDEX fixture_other_identity ON tunnel_configs(owner_id,name)')
    logic=TunnelLogic();logic.db=db
    source='https://example.test/fixture'
    first=logic._register_sub_source(901,source,'first')
    assert first
    with pytest.raises(UserError,match='ساختار ثبت اشتراک'):
        logic._register_sub_source(902,source,'second')
    assert 'scoped_config_identity' in run_startup_migrations(db)
    assert db.execute("SELECT to_regclass('fixture_old_unique_url') AS a,to_regclass('fixture_legacy_global_url') AS b,to_regclass('fixture_other_identity') AS c",fetch='one')=={'a':None,'b':None,'c':'fixture_other_identity'}
    second=logic._register_sub_source(902,source,'second')
    assert second!=first
    assert logic._register_sub_source(901,source,'renamed')==first
    rows=db.execute("SELECT id,owner_id,name,last_status,last_ping,quality_score FROM tunnel_configs ORDER BY owner_id",fetch='all')
    assert [dict(r) for r in rows]==[
        {'id':first,'owner_id':901,'name':'first','last_status':'Pending','last_ping':None,'quality_score':0},
        {'id':second,'owner_id':902,'name':'second','last_status':'Pending','last_ping':None,'quality_score':0}]
    # Repeated startup or migration must preserve every registered source.
    assert run_startup_migrations(db)==[]
    assert db.execute('SELECT COUNT(*) AS n FROM tunnel_configs',fetch='one')['n']==2


def test_scoped_config_repair_preserves_unique_referenced_by_foreign_key(isolated_database):
    from subscription_health import install_scoped_config_identity
    from tunnel_logic import TunnelLogic
    from user_errors import UserError
    db,_=isolated_database
    db.execute('INSERT INTO users(user_id) VALUES(901),(902)')
    db.execute('ALTER TABLE tunnel_configs ADD CONSTRAINT fixture_referenced_link UNIQUE(link)')
    db.execute('CREATE TABLE fixture_reference(link TEXT REFERENCES tunnel_configs(link))')
    logic=TunnelLogic();logic.db=db
    source='https://example.test/fixture'
    first=logic._register_sub_source(901,source,'first')
    db.execute('INSERT INTO fixture_reference(link) VALUES(%s)',(source,))
    install_scoped_config_identity(db)
    assert db.execute("SELECT to_regclass('fixture_referenced_link') AS idx",fetch='one')['idx']
    assert db.execute('SELECT COUNT(*) AS n FROM fixture_reference',fetch='one')['n']==1
    assert logic._register_sub_source(901,source,'first')==first
    with pytest.raises(UserError,match='ساختار ثبت اشتراک'):
        logic._register_sub_source(902,source,'second')


def test_reciprocal_workspace_confirm_merge_shared_legacy_premium_and_leave(isolated_database):
    from schema_migrations import run_startup_migrations
    from workspace_service import WorkspaceService, ACTOR_ID, WorkspaceError
    from pro_store import ProStore
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("""INSERT INTO users(user_id,full_name,plan_type,server_limit,wallet_balance)
                   VALUES(901,'Leader',0,2,111),(902,'Member',1,10,222),(903,'Other',0,2,333)""")
    db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'leader fixture','192.0.2.1'),(902,'member fixture','192.0.2.2')")
    db.execute("INSERT INTO settings(owner_id,key,value) VALUES(901,'shared','leader'),(902,'shared','member'),(902,'member_setting','fixture')")
    db.execute("INSERT INTO tunnel_configs(owner_id,type,name,link) VALUES(902,'single','fixture','vless://synthetic-workspace-fixture')")
    service=WorkspaceService(db)
    req=service.request(901,902)
    with pytest.raises(WorkspaceError):service.decide(903,req,True)
    actor=ACTOR_ID.set(902)
    try:
        assert service.decide(902,req,True)==(901,True)
        assert db.workspace_owner(902)==901
        assert ProStore(db).role(902,901)=='manager'
        assert db.workspace_server_limit(901)==db.workspace_server_limit(902)==10
        assert db.get_effective_user(901)['plan_type']==db.get_effective_user(902)['plan_type']==1
        assert db.get_user(901)['plan_type']==0
        assert db.get_user(902)['wallet_balance']==222
        assert db.execute("SELECT value FROM settings WHERE owner_id=901 AND key='member_setting'",fetch='one')['value']=='fixture'
        assert db.execute("SELECT value FROM settings WHERE owner_id=901 AND key='shared'",fetch='one')['value']=='leader'
        assert len(db.get_all_user_servers(902))==2
        # Authenticated teammate can mutate a resource originally owned by the root.
        db.execute("UPDATE servers SET name='team edited' WHERE owner_id=901 AND name='leader fixture'")
        assert service.leave(902)==901
        assert db.workspace_owner(902)==902
        assert ProStore(db).role(902,901) is None
        assert db.get_effective_user(901)['plan_type']==0
        assert db.get_effective_user(902)['plan_type']==1
        assert db.get_user(902)['wallet_balance']==222
        assert db.get_all_user_servers(902)==[]
        assert len(db.get_all_user_servers(901))==2
        with pytest.raises(Exception,match='WORKSPACE_FORBIDDEN'):
            db.execute("UPDATE servers SET name='forbidden' WHERE owner_id=901")
    finally:ACTOR_ID.reset(actor)


def test_workspace_merge_rollback_includes_membership(isolated_database):
    from workspace_service import WorkspaceService,ACTOR_ID
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Leader'),(902,'Member')")
    db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(902,'member fixture','192.0.2.2')")
    db.execute("INSERT INTO settings(owner_id,key,value) VALUES(902,'fixture','value')")
    svc=WorkspaceService(db);req=svc.request(901,902)
    db.execute("""CREATE FUNCTION reject_fixture_merge() RETURNS trigger LANGUAGE plpgsql
                  AS $$ BEGIN RAISE EXCEPTION 'fixture merge failure'; END $$""")
    db.execute("CREATE TRIGGER z_reject_fixture BEFORE INSERT ON settings FOR EACH ROW EXECUTE FUNCTION reject_fixture_merge()")
    token=ACTOR_ID.set(902)
    try:
        with pytest.raises(Exception,match='fixture merge failure'):svc.decide(902,req,True)
    finally:ACTOR_ID.reset(token)
    assert svc.owner(902)==902 and svc.members(901)==[901]
    assert len(db.get_all_user_servers(902))==1 and not db.get_all_user_servers(901)
    assert db.execute('SELECT state FROM sonar_workspace_requests WHERE id=%s',(req,),fetch='one')['state']=='pending'


def test_admin_inventory_management_does_not_make_team_members_super_admin(isolated_database):
    import asyncio
    from fastapi import FastAPI,HTTPException
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from web_operations import make_router
    from schema_migrations import run_startup_migrations
    from workspace_service import ACTOR_ID
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Admin'),(902,'Member'),(903,'Private owner')")
    db.execute("INSERT INTO sonar_workspaces(member_id,owner_id) VALUES(901,901),(902,901)")
    sid=db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(903,'fixture','192.0.2.3') RETURNING id",fetch='one')['id']
    assert db.get_server_for_user(sid,901,901)['owner_id']==903
    assert db.get_server_for_user(sid,902,901) is None
    current={'uid':901}
    async def guarded(fn,*args,**kwargs):
        tok=ACTOR_ID.set(current['uid'])
        try:return await asyncio.to_thread(fn,*args,**kwargs)
        except PermissionError:raise HTTPException(403)
        except ValueError:raise HTTPException(400)
        finally:ACTOR_ID.reset(tok)
    app=FastAPI();app.include_router(make_router(SimpleNamespace(db=db),lambda:current['uid'],guarded,901))
    # The fixture SQL trigger's installation admin is the configured root.
    db.execute("UPDATE sonar_installation SET admin_id=901 WHERE id=1")
    with TestClient(app) as client:
        assert client.post(f'/api/operations/server/{sid}/rename',json={'name':'admin changed'}).status_code==200
        assert db.get_server_by_id(sid)['name']=='admin changed'
        current['uid']=902
        assert client.post(f'/api/operations/server/{sid}/rename',json={'name':'forged change'}).status_code==403
        current['uid']=901
        assert client.post(f'/api/operations/server/{sid}/enabled',json={'enabled':False}).status_code==200
        assert not db.get_server_by_id(sid)['is_active']
        assert client.post(f'/api/operations/server/{sid}/delete',json={'confirm_id':sid,'confirm_name':'wrong'}).status_code==400
        assert client.post(f'/api/operations/server/{sid}/delete',json={'confirm_id':sid,'confirm_name':'admin changed'}).status_code==200
        assert db.get_server_by_id(sid) is None


def test_fleet_repeat_queue_is_idempotent_and_private_servers_remain_private(isolated_database):
    from monitor_fleet import queue_installs,install_candidates
    from web_agent_jobs import queue
    from schema_migrations import run_startup_migrations
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Admin'),(902,'Private owner')")
    sid=db.execute("INSERT INTO servers(owner_id,name,ip,location_type,is_active,ws_port) VALUES(901,'owned','192.0.2.1','ir',1,8080) RETURNING id",fetch='one')['id']
    other=db.execute("INSERT INTO servers(owner_id,name,ip,location_type,is_active) VALUES(902,'private','192.0.2.2','ext',1) RETURNING id",fetch='one')['id']
    first=queue_installs(db,901,[sid],'stored')
    assert first==queue_installs(db,901,[sid,sid],'stored')
    assert db.execute('SELECT count(*) AS n FROM monitor_fleet_install_jobs',fetch='one')['n']==1
    with pytest.raises(ValueError):queue_installs(db,901,[sid],'automatic')
    with pytest.raises(PermissionError):queue_installs(db,901,[other],'stored')
    assert db.execute('SELECT count(*) AS n FROM monitor_fleet_install_jobs',fetch='one')['n']==1
    with pytest.raises(ValueError,match='fleet installation'):
        queue(db,901,sid,8080,901)
    with pytest.raises(PermissionError):
        queue(db,901,other,8080,901)
    # An explicitly shared team grants technical access, not global approval.
    db.execute("INSERT INTO sonar_workspaces(member_id,owner_id) VALUES(902,902),(901,902)")
    assert {row['id'] for row in install_candidates(db,901)}=={sid,other}
    job=queue_installs(db,901,[other],'stored')
    assert len(job)==1
    assert not db.execute("SELECT 1 FROM monitor_fleet_nodes WHERE server_id=%s",(other,),fetch='one')
    db.execute('DELETE FROM sonar_workspaces WHERE member_id=901')
    with pytest.raises(PermissionError):
        queue_installs(db,901,[other],'stored')


def test_workspace_leave_api_requires_confirmation_and_preserves_team(isolated_database):
    from fastapi import FastAPI,HTTPException
    from fastapi.testclient import TestClient
    from control_api import router
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    db,_=isolated_database;run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Leader'),(902,'Member')")
    db.execute("INSERT INTO sonar_workspaces(member_id,owner_id) VALUES(901,901),(902,901)")
    sid=db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'team fixture','192.0.2.1') RETURNING id",fetch='one')['id']
    uid={'value':902}
    async def guarded(fn,*args,**kwargs):return fn(*args,**kwargs)
    app=FastAPI();app.include_router(router(ProStore(db),lambda:uid['value'],guarded))
    with TestClient(app) as client:
        assert client.get('/api/control/workspaces/membership').json()=={'owner':901,'can_leave':True,'members':2}
        assert client.post('/api/control/workspaces/leave',json={'confirmed':False}).status_code==400
        assert db.workspace_owner(902)==901
        assert client.post('/api/control/workspaces/leave',json={'confirmed':True}).json()=={'ok':True,'workspace':902}
        assert client.get('/api/control/workspaces/membership').json()=={'owner':902,'can_leave':False,'members':1}
        assert db.get_server_by_id(sid)['owner_id']==901
        uid['value']=901
        assert client.post('/api/control/workspaces/leave',json={'confirmed':True}).status_code==409


def test_workspace_uses_one_highest_active_commercial_plan_without_mixing_limits(isolated_database):
    from psycopg2.extras import Json
    from schema_migrations import run_startup_migrations
    from workspace_service import WorkspaceService,ACTOR_ID
    from billing import Billing
    from consumption import consume
    from user_errors import UserError
    db,_=isolated_database;run_startup_migrations(db);billing=Billing(db)
    db.execute("INSERT INTO users(user_id,full_name,plan_type,wallet_balance) VALUES(901,'Leader',0,111),(902,'Member',1,222),(903,'Other',0,333)")
    def snapshot(name,servers,configs,daily,price):
        return {'name':name,'price':price,'days':30,'limits':{'servers':servers,'configs':configs,'websites':3,'agents':3,'team':2,'destinations':3},
                'features':{'agents':True},'policy':{'min_interval_seconds':60,'retention_days':30},'consumption':{'config_tests_daily':daily}}
    db.execute("INSERT INTO sonar_subscriptions(user_id,snapshot,expires_at) VALUES(%s,%s,NOW()+INTERVAL '1 day'),(%s,%s,NOW()+INTERVAL '2 days')",
               (901,Json(snapshot('Small',2,100,10,0)),902,Json(snapshot('High',6,10,3,2000))))
    consume(db,901,'config_tests_daily','fixture-root')
    consume(db,902,'config_tests_daily','fixture-member')
    service=WorkspaceService(db);req=service.request(901,902)
    actor=ACTOR_ID.set(902)
    try:assert service.decide(902,req,True)==(901,True)
    finally:ACTOR_ID.reset(actor)
    for uid in (901,902):
        effective=billing.workspace_subscription(uid)
        assert effective['snapshot']['name']=='High'
        assert effective['limits']['servers']==6
        assert effective['limits']['configs']==10  # not the smaller plan's 100
        assert db.workspace_server_limit(uid)==6
        assert db.get_effective_user(uid)['plan_type']==1
        assert db.check_access(uid)[0]
    assert billing.subscription(901)['snapshot']['name']=='Small'
    assert billing.account(901)['workspace_entitlement']['limits']['configs']==10
    assert billing.account(901)['user']['wallet_balance']==111
    assert 'user_id' not in billing.account(901)['workspace_entitlement']
    consume(db,901,'config_tests_daily','fixture-third')
    with pytest.raises(UserError):consume(db,901,'config_tests_daily','fixture-fourth')
    db.execute("UPDATE sonar_subscriptions SET status='suspended' WHERE user_id=901")
    assert db.check_access(901)[0] and db.workspace_server_limit(901)==6
    for i in range(6):
        db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,%s,%s)",(f'fixture {i}',f'192.0.2.{i+1}'))
    with pytest.raises(Exception,match='QUOTA_EXCEEDED:servers'):
        db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'over quota','192.0.2.99')")
    assert service.leave(902)==901
    assert billing.workspace_subscription(902)['snapshot']['name']=='High'
    assert billing.workspace_subscription(901)['snapshot']['name']=='Small'
    assert not db.check_access(901)[0]
    assert len(db.get_all_user_servers(901))==6  # downgrade never deletes resources


def test_workspace_successor_atomic_transfer(isolated_database):
    from schema_migrations import run_startup_migrations
    from workspace_service import WorkspaceService,WorkspaceError,ACTOR_ID
    db,_=isolated_database
    run_startup_migrations(db)
    service=WorkspaceService(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'A'),(902,'B'),(903,'C'),(904,'D')")
    for member in (902,903):
        service.decide(member,service.request(901,member),True)
    db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'test','192.0.2.1')")
    db.execute("INSERT INTO settings(owner_id,key,value) VALUES(901,'demo','preserved')")
    with pytest.raises(WorkspaceError):service.transfer_and_leave(902,903)
    with pytest.raises(WorkspaceError):service.transfer_and_leave(901,904)
    db.execute("INSERT INTO rs_api_tokens(owner_id,actor_id,label,token_hash,scopes) VALUES(901,901,'fixture',repeat('a',64),ARRAY['servers:read'])")
    db.execute("INSERT INTO sonar_team_invites(owner_id,member_id,role) VALUES(901,904,'viewer')")
    db.execute("INSERT INTO pro_team(owner_id,member_id,role) VALUES(901,904,'viewer')")
    actor=ACTOR_ID.set(901)
    try:
        db.execute("""CREATE FUNCTION reject_transfer() RETURNS trigger LANGUAGE plpgsql
             AS $$ BEGIN RAISE EXCEPTION 'rollback fixture'; END $$""")
        db.execute("CREATE TRIGGER reject_transfer BEFORE UPDATE ON settings FOR EACH ROW EXECUTE FUNCTION reject_transfer()")
        with pytest.raises(Exception,match='rollback fixture'):service.transfer_and_leave(901,902)
        assert service.owner(903)==901 and len(db.get_all_user_servers(901))==1
        db.execute('DROP TRIGGER reject_transfer ON settings')
        assert db.execute('SELECT revoked_at FROM rs_api_tokens',fetch='one')['revoked_at'] is None
        assert service.transfer_and_leave(901,902)==902
        assert db.execute('SELECT revoked_at FROM rs_api_tokens WHERE owner_id=902',fetch='one')['revoked_at']
        assert db.execute('SELECT status FROM sonar_team_invites',fetch='one')['status']=='revoked'
        assert db.execute('SELECT role FROM pro_team WHERE owner_id=902 AND member_id=904',fetch='one')['role']=='viewer'
        assert service.members(902)==[902,903] and service.owner(901)==901
        assert not db.get_all_user_servers(901) and len(db.get_all_user_servers(903))==1
        assert db.get_setting(902,'demo')=='preserved'
        assert db.execute("SELECT actor_id FROM pro_audit WHERE event='workspace.transfer' AND owner_id=902",fetch='one')['actor_id']==901
        with pytest.raises(Exception,match='WORKSPACE_FORBIDDEN'):db.execute("UPDATE servers SET name='denied' WHERE owner_id=902")
    finally:ACTOR_ID.reset(actor)


def test_workspace_transfer_api_confirmation(isolated_database):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from control_api import router
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'A'),(902,'B')")
    db.execute("INSERT INTO sonar_workspaces(member_id,owner_id) VALUES(901,901),(902,901)")
    from pro_portal import guarded
    app=FastAPI()
    app.include_router(router(ProStore(db),lambda:901,guarded))
    with TestClient(app) as client:
        assert client.get('/api/control/workspaces/membership').json()['successors']==[902]
        path='/api/control/workspaces/transfer'
        assert client.post(path,json={'successor':902,'confirmed':False}).status_code==422
        assert client.post(path,json={'successor':903,'confirmed':True}).status_code==409
        assert client.post(path,json={'successor':902,'confirmed':True}).status_code==200
        assert db.workspace_owner(902)==902


def test_owner_install_grant_is_scoped_revocable_and_audited(isolated_database,monkeypatch):
    from schema_migrations import run_startup_migrations
    from monitor_fleet import install_candidates,queue_installs,set_install_grant
    from workspace_service import ACTOR_ID
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("UPDATE sonar_installation SET admin_id=901 WHERE id=1")
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Admin'),(902,'Owner'),(903,'Other')")
    sid=db.execute("INSERT INTO servers(owner_id,name,ip,port) VALUES(902,'fixture','192.0.2.1',22) RETURNING id",fetch='one')['id']
    def revision():
        return db.execute('SELECT xmin::text AS rev FROM servers WHERE id=%s',(sid,),fetch='one')['rev']
    with pytest.raises(PermissionError):queue_installs(db,901,[sid],'stored')
    token=ACTOR_ID.set(902)
    try:
        with pytest.raises(PermissionError):set_install_grant(db,903,sid,901,True,revision())
        with pytest.raises(PermissionError):set_install_grant(db,902,sid,903,True,revision())
        with pytest.raises(ValueError):set_install_grant(db,902,sid,901,True,'stale')
        set_install_grant(db,902,sid,901,True,revision())
        assert not install_candidates(db,903)
        assert [x['id'] for x in install_candidates(db,901)]==[sid]
        assert not db.execute('SELECT 1 FROM monitor_fleet_nodes WHERE server_id=%s',(sid,),fetch='one')
        job=queue_installs(db,901,[sid],'stored')[0]
        import asyncio,secure_handlers,workspace_ui,settings
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        with monkeypatch.context() as patch:
            patch.setattr(secure_handlers,'Database',lambda:db)
            patch.setattr(secure_handlers,'SUPER_ADMIN_ID',901)
            patch.setattr(settings,'SUPER_ADMIN_ID',901)
            patch.setattr(workspace_ui,'db',db)
            patch.setattr(workspace_ui,'show',AsyncMock())
            patch.setattr(db,'check_access',lambda *a:(False,'expired'))
            ctx=SimpleNamespace(user_data={})
            def allowed(data):
                return secure_handlers._access_sync(902,data,'install_permission','workspace_ui')
            def click(data):
                assert allowed(data)
                update=SimpleNamespace(effective_user=SimpleNamespace(id=902),callback_query=SimpleNamespace(data=data))
                asyncio.run(workspace_ui.install_permission(update,ctx))
                return workspace_ui.show.await_args.args[2].inline_keyboard[0][0].callback_data
            assert not allowed('ui_grant_confirm_'+'f'*20)
            view=click('ui_grant_list_0')
            assert view==f'ui_grant_view_{sid}'
            revoke=click(view)
            assert revoke==f'ui_grant_revoke_{sid}'
            click(revoke)
        assert db.execute('SELECT error_code FROM monitor_fleet_install_jobs WHERE id=%s',(job,),fetch='one')['error_code']=='GRANT_REVOKED'
        set_install_grant(db,902,sid,901,True,revision())
        db.execute("UPDATE servers SET ip='192.0.2.2' WHERE id=%s",(sid,))
        assert not install_candidates(db,901)
        assert len(db.execute("SELECT id FROM pro_audit WHERE event LIKE 'agent.install_grant.%'",fetch='all'))==4
    finally:ACTOR_ID.reset(token)


def test_completed_observation_releases_only_its_own_lease(isolated_database):
    from schema_migrations import run_startup_migrations
    from notification_api import claim_sample
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    server=db.execute("INSERT INTO servers(owner_id,name,ip,port) VALUES(901,'A','192.0.2.1',22) RETURNING *",fetch='one')
    sid=server['id']
    old=dict(server,_sample_lease=claim_sample(db,sid))
    assert db.persist_server_observation(old,{'status':'Online'})
    assert not claim_sample(db,sid)
    db.execute("UPDATE servers SET next_observation_at=NOW()-INTERVAL '1 second' WHERE id=%s",(sid,))
    new=dict(server,_sample_lease=claim_sample(db,sid))
    assert new['_sample_lease'] and new['_sample_lease']!=old['_sample_lease']
    assert not db.persist_server_observation(old,{'status':'Offline'})
    assert db.get_server_by_id(sid)['last_status']=='Online'
    assert db.persist_server_observation(new,{'status':'Online'})
    assert not db.persist_server_observation(new,{'status':'Offline'})
    db.execute("UPDATE servers SET next_observation_at=NOW()-INTERVAL '1 second' WHERE id=%s",(sid,))
    changed=dict(server,_sample_lease=claim_sample(db,sid))
    db.execute("UPDATE servers SET ip='192.0.2.2' WHERE id=%s",(sid,))
    assert not db.persist_server_observation(changed,{'status':'Offline'})


def test_recovery_waits_for_failure_delivery_and_reports_duration(isolated_database):
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    from service_jobs import claim_notifications,mark_notification
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Test')")
    sid=db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'Edge','192.0.2.1') RETURNING id",fetch='one')['id']
    pro=ProStore(db)
    pro.record_server_observation(901,sid,False,1,'Edge')
    db.execute("UPDATE pro_incidents SET opened_at=NOW()-INTERVAL '190 seconds' WHERE resource_id=%s",(sid,))
    pro.record_server_observation(901,sid,True,1,'Edge')
    down,=claim_notifications(db)
    assert down['event_type']=='server_down'
    assert not claim_notifications(db)
    mark_notification(db,down['id'],'failed')
    assert not claim_notifications(db)
    db.execute("UPDATE pro_notification_outbox SET next_attempt_at=NOW() WHERE id=%s",(down['id'],))
    retry,=claim_notifications(db)
    assert retry['id']==down['id']
    mark_notification(db,retry['id'],'sent')
    up,=claim_notifications(db)
    assert up['event_type']=='recovery'
    assert all(f'شناسه اختلال: {sid}-1' in x['message'] for x in (down,up))
    assert '3 دقیقه و 10 ثانیه' in up['message']


def test_quick_heartbeat_transitions_and_enrollment_fence(isolated_database,monkeypatch):
    import asyncio
    import cronjobs
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    aid=db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        VALUES('192.0.2.1',22,8080,'fixture','fixture') RETURNING id""",fetch='one')['id']
    sid=db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id)
        VALUES(901,'Edge','192.0.2.1',22,8080,%s) RETURNING id""",(aid,),fetch='one')['id']
    db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'Unenrolled','192.0.2.2')")
    ProStore(db).set_preference(901,901,'server_failure_threshold',2)
    monkeypatch.setattr(cronjobs,'db',db)
    async def sample(row,slots):
        assert row['id']==sid
        return sample.signal
    monkeypatch.setattr(cronjobs,'_heartbeat_signal',sample)
    def tick(value):
        sample.signal=value
        db.execute("UPDATE servers SET quick_agent_at=NOW()-INTERVAL '10 seconds'")
        db.execute("UPDATE pro_job_cursors SET updated_at=NOW()-INTERVAL '10 seconds' WHERE name='quick_heartbeat'")
        db.execute("UPDATE pro_server_monitor_state SET last_checked_at=NOW()-INTERVAL '10 seconds'")
        asyncio.run(cronjobs.quick_heartbeat_job(None))
    tick(False)
    tick(False)
    tick(False)
    tick(None)
    assert db.get_server_by_id(sid)['last_status']=='Offline'
    tick(True)
    assert db.get_server_by_id(sid)['last_status']=='Online'
    assert [r['event_type'] for r in db.execute('SELECT event_type FROM pro_notification_outbox ORDER BY id',fetch='all')]==['server_down','recovery']
    assert not cronjobs._heartbeat_candidates(db)
    db.execute("UPDATE pro_job_cursors SET updated_at=NOW()-INTERVAL '10 seconds' WHERE name='quick_heartbeat'")
    row,=cronjobs._heartbeat_candidates(db)
    db.execute("UPDATE pro_server_monitor_state SET last_checked_at=NOW()-INTERVAL '10 seconds'")
    db.execute("UPDATE agent_nodes SET agent_token='changed' WHERE id=%s",(aid,))
    cronjobs._store_heartbeat(db,row,False)
    assert db.execute('SELECT consecutive_failures FROM pro_server_monitor_state',fetch='one')['consecutive_failures']==0


def test_quick_heartbeat_distinguishes_agent_from_host(monkeypatch):
    import asyncio,cronjobs,ipaddress
    from unittest.mock import AsyncMock,Mock
    from types import SimpleNamespace
    row={'ip':'192.0.2.1','port':22,'ws_port':8080}
    ws=AsyncMock(return_value={'error':'not enrolled'})
    tcp=AsyncMock(side_effect=asyncio.TimeoutError())
    monkeypatch.setattr(cronjobs.ServerMonitor,'ws_send_command',ws)
    monkeypatch.setattr(asyncio,'open_connection',tcp)
    assert asyncio.run(cronjobs._heartbeat_signal(row)) is None
    ws.assert_not_awaited()
    monkeypatch.setattr(ipaddress,'ip_address',lambda ip:SimpleNamespace(is_global=True,is_multicast=False,is_reserved=False))
    assert asyncio.run(cronjobs._heartbeat_signal(row)) is None
    tcp.assert_not_awaited()
    ws.return_value={'error':'timeout'}
    assert asyncio.run(cronjobs._heartbeat_signal(row)) is False
    tcp.side_effect=None
    tcp.return_value=(None,Mock())
    assert asyncio.run(cronjobs._heartbeat_signal(row)) is None
    ws.return_value={'status':'Online'}
    assert asyncio.run(cronjobs._heartbeat_signal(row)) is True


def test_web_heartbeat_rotation_and_full_probe_exclusion(isolated_database,monkeypatch):
    import asyncio
    import cronjobs
    from notification_api import claim_sample
    from schema_migrations import run_startup_migrations
    from service_jobs import web_heartbeat_worker
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) SELECT i,'Fixture' FROM generate_series(901,940) i")
    db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        SELECT '192.0.2.'||i,22,8080,'fixture','fixture' FROM generate_series(1,40) i""")
    db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id)
        SELECT 900+row_number() OVER(ORDER BY id),'Edge',ip,22,8080,id FROM agent_nodes""")
    seen=set()
    stop=asyncio.Event()
    async def sample(row,slots):
        seen.add(row['id'])
        stop.set()
        return None
    monkeypatch.setattr(cronjobs,'_heartbeat_signal',sample)
    asyncio.run(asyncio.wait_for(web_heartbeat_worker(db,stop),5))
    assert len(seen)==16
    assert not cronjobs._heartbeat_candidates(db)
    def advance():
        db.execute("UPDATE pro_job_cursors SET updated_at=NOW()-INTERVAL '10 seconds' WHERE name='quick_heartbeat'")
        return cronjobs._heartbeat_candidates(db)
    for _ in range(2):
        rows=advance()
        assert len(rows)==16
        seen.update(r['id'] for r in rows)
    assert len(seen)==40
    row=rows[0]
    assert claim_sample(db,row['id'])
    cronjobs._store_heartbeat(db,row,False)
    assert not db.execute("SELECT 1 FROM pro_server_monitor_state WHERE server_id=%s",(row['id'],),fetch='one')
    assert row['id'] not in {r['id'] for _ in range(3) for r in advance()}


def test_web_delivery_during_blocked_probe_and_retry(isolated_database,monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    import bot_emoji, service_jobs
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    db.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
        VALUES(901,'server:1:1','server_down','down'),(901,'server:1:2','recovery','up')""")
    attempts=[]
    async def scenario():
        stop=asyncio.Event()
        started=asyncio.Event()
        async def blocked(context,db):
            started.set()
            await stop.wait()
        @asynccontextmanager
        async def client():
            yield object()
        async def themed(token,db):
            return client()
        async def send(context,owner,message,*args,**kwargs):
            attempts.append(message.splitlines()[0])
            stop.set()
            return len(attempts)>1
        monkeypatch.setattr(service_jobs,'service_check_job',blocked)
        monkeypatch.setattr(service_jobs,'send_notification',send)
        monkeypatch.setattr(bot_emoji,'themed_bot',themed)
        task=asyncio.create_task(service_jobs.web_worker(db,stop))
        await started.wait()
        try:
            await asyncio.wait_for(service_jobs.web_notification_worker(db,stop,lambda:'fixture'),4)
        finally:
            stop.set()
            await task
    asyncio.run(scenario())
    assert attempts==['down']
    assert not db.execute('SELECT 1 '+service_jobs._DUE_NOTIFICATIONS,(),fetch='one')
    db.execute("UPDATE pro_notification_outbox SET next_attempt_at=NOW() WHERE attempts=1")
    asyncio.run(scenario())
    asyncio.run(scenario())
    assert attempts==['down','down','up']
    assert db.execute("SELECT COUNT(*) n FROM pro_notification_outbox WHERE sent_at IS NOT NULL",fetch='one')['n']==2


def test_heartbeat_transport_pool_pressure(isolated_database,monkeypatch):
    import asyncio,core,cronjobs,ipaddress
    from unittest.mock import AsyncMock
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) SELECT i,'Fixture' FROM generate_series(901,916) i")
    db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        SELECT '192.0.2.'||i,22,8080,'fixture','fixture' FROM generate_series(1,16) i""")
    db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id)
        SELECT 900+row_number() OVER(ORDER BY id),'Edge',ip,22,8080,id FROM agent_nodes""")
    monkeypatch.setattr(core.sec,'decrypt',lambda value:'fixture')
    # Keep the fixture address unchanged for transport lookup.
    class Address(str):
        is_global=True
        is_multicast=is_reserved=False
    monkeypatch.setattr(ipaddress,'ip_address',Address)
    request=AsyncMock(return_value={'status':'Online'})
    monkeypatch.setattr(core.GLOBAL_WS_POOL,'request',request)
    asyncio.run(cronjobs.quick_heartbeat_job(None,db))
    assert request.await_count==16
    assert db.execute('SELECT count(*) n FROM pro_server_monitor_state',fetch='one')['n']==16


def test_resource_history_and_order_across_samples(isolated_database):
    from schema_migrations import run_startup_migrations
    from service_jobs import claim_notifications,mark_notification
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    server=db.execute("INSERT INTO servers(owner_id,name,ip) VALUES(901,'Edge','192.0.2.1') RETURNING *",fetch='one')
    db.execute("INSERT INTO settings(owner_id,key,value) VALUES(901,'ram_threshold','88')")
    def sample(**stats):
        assert db.persist_server_observation(server,dict(status='Online',**stats))
    db.execute("UPDATE servers SET maintenance_until=NOW()+INTERVAL '1 hour'")
    sample(cpu=99)
    db.execute("UPDATE servers SET maintenance_until=NULL")
    sample(cpu=81,ram=86,disk=30)
    sample(cpu=86)
    sample(cpu=97)
    sample(cpu=96)
    sample(cpu=None)
    sample(cpu=101)
    row,=db.execute('SELECT * FROM pro_incidents',fetch='all')
    assert (row['kind'],row['severity'],row['occurrences'],row['status'])==('resource_cpu','critical',4,'open')
    db.execute("UPDATE pro_incidents SET opened_at=NOW()-INTERVAL '12 minutes',updated_at=NOW()-INTERVAL '11 minutes'")
    sample(cpu=96)
    sample(cpu=96)
    sample(cpu=25)
    sample(cpu=25)
    assert db.execute('SELECT status FROM pro_incidents',fetch='one')['status']=='resolved'
    for phase in ('open','critical','reminder','recovery'):
        item,=claim_notifications(db)
        assert item['event_type']=='resource_'+phase
        assert str(row['id']) in item['message']
        mark_notification(db,item['id'],'sent')
    sample(ram=88,disk=91)
    assert len(claim_notifications(db))==2


def test_server_thresholds_isolated_and_inherited(isolated_database):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from control_api import policy_router
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'A'),(902,'B')")
    servers=db.execute("""INSERT INTO servers(owner_id,name,ip) VALUES
        (901,'A','192.0.2.1'),(901,'B','192.0.2.2'),(902,'C','192.0.2.3') RETURNING *""",fetch='all')
    db.execute("INSERT INTO settings(owner_id,key,value) VALUES(901,'ram_threshold','87')")
    app=FastAPI()
    async def guarded(fn):
        return fn()
    app.include_router(policy_router(ProStore(db),lambda:901,guarded))
    url=lambda server:f"/api/control/servers/{server['id']}/thresholds"
    with TestClient(app) as client:
        for bad in (0,101,False,1.5):
            assert client.put(url(servers[0]),json={'cpu_threshold':bad}).status_code==422
        assert client.get(url(servers[2])).status_code==404
        assert client.put(url(servers[2]),json={'disk_threshold':9}).status_code==404
        values={'cpu_threshold':60,'disk_threshold':95}
        assert client.put(url(servers[0]),json=values).json()==values
        assert client.get(url(servers[0])).json()==values
        assert client.get(url(servers[1])).json()=={}
        stats=dict(status='Online',cpu=70,ram=84,disk=92)
        for server in servers[:2]:
            assert db.persist_server_observation(server,stats)
        rows=db.execute('SELECT resource_id,kind FROM pro_incidents',fetch='all')
        assert {(r['resource_id'],r['kind']) for r in rows}=={
            (servers[0]['id'],'resource_cpu'),(servers[1]['id'],'resource_disk')}
        assert client.put(url(servers[0]),json={}).json()=={}
        assert db.persist_server_observation(servers[0],stats)
        assert db.execute("SELECT status FROM pro_incidents WHERE kind='resource_cpu'",fetch='one')['status']=='resolved'
        assert db.execute("SELECT count(*) n FROM pro_audit WHERE event='server.thresholds'",fetch='one')['n']==2


def test_quick_agent_path_and_resource_events(isolated_database):
    import cronjobs
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    aid=db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        VALUES('192.0.2.1',22,8080,'fixture','fixture') RETURNING id""",fetch='one')['id']
    srv=db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id,last_status)
        VALUES(901,'Edge','192.0.2.1',22,8080,%s,'Online') RETURNING *""",(aid,),fetch='one')
    def tick(signal,seconds=10,**resources):
        db.execute("""UPDATE servers SET quick_agent_at=quick_agent_at-%s*INTERVAL '1 second',
            quick_resource_at=quick_resource_at-%s*INTERVAL '1 second'""",(seconds,seconds))
        db.execute("UPDATE pro_job_cursors SET updated_at=NOW()-INTERVAL '10 seconds'")
        db.execute("UPDATE pro_server_monitor_state SET last_checked_at=NOW()-INTERVAL '10 seconds'")
        row,=cronjobs._heartbeat_candidates(db)
        row.update(ssh_reachable=signal is None,resources=resources)
        cronjobs._store_heartbeat(db,row,signal)
    def events():
        return [r['event_type'] for r in db.execute('SELECT event_type FROM pro_notification_outbox ORDER BY id',fetch='all')]
    tick(None)
    tick(None)
    tick(None,60)
    tick(None)
    assert not events()
    tick(None)
    tick(None)
    assert events()==['agent_down']
    assert db.get_server_by_id(srv['id'])['last_status']=='Online'
    tick(True,cpu=98)
    tick(True,cpu=20)
    assert events()==['agent_down','agent_recovery','resource_open']
    tick(True,cpu=20)
    assert events()[-1]=='resource_recovery'
    tick(None)
    tick(None)
    tick(None)
    assert db.persist_server_observation(srv,dict(status='Online',transport='wss',agent_status='Online'))
    assert events()[-2:]==['agent_down','agent_recovery']
    assert not db.execute("SELECT id FROM pro_incidents WHERE status<>'resolved'",fetch='one')


def test_local_websocket_rtt_separate_from_agent_work(monkeypatch):
    import asyncio,websockets,ws_client
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    async def agent(ws):
        await ws.recv()
        await asyncio.sleep(.12)
        await ws.send('{"status":"Online","_local_timing":{"rtt_ms":99999}}')
    async def run():
        pool=ws_client.WebSocketPool()
        async with websockets.serve(agent,'127.0.0.1',0) as listener:
            port=listener.sockets[0].getsockname()[1]
            async with websockets.connect(f'ws://127.0.0.1:{port}') as ws:
                conn=SimpleNamespace(ws=ws,lock=asyncio.Lock())
                monkeypatch.setattr(pool,'_acquire',AsyncMock(return_value=conn))
                monkeypatch.setattr(pool,'_release',lambda conn:None)
                result=await pool.request('127.0.0.1',port,'fixture',{'action':'get_stats'},measure_path=True)
                timing=result['_local_timing']
                assert timing['response_ms']>=100
                assert 0<=timing['rtt_ms']<timing['response_ms']
    asyncio.run(run())


def test_path_quality_hysteresis_and_missing_data(isolated_database):
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    sid=db.execute("INSERT INTO servers(owner_id,name,ip,last_status) VALUES(901,'Edge','192.0.2.1','Online') RETURNING id",fetch='one')['id']
    def sample(rtt,response=200):
        with db.get_connection() as (conn,cur):
            cur.execute("SELECT name,path_quality,true AS recent_quality,true AS resources_enabled FROM servers WHERE id=%s FOR UPDATE",(sid,))
            ProStore.record_path_quality(cur,901,sid,cur.fetchone(),True,dict(rtt_ms=rtt,response_ms=response))
            conn.commit()
    def events():
        return [r['event_type'] for r in db.execute('SELECT event_type FROM pro_notification_outbox ORDER BY id',fetch='all')]
    for v in [900,900,None,900,900]:
        sample(v)
    assert not events()
    for v in [900,900,280,100,None,100]:
        sample(v)
    assert events()==['quality_high']
    sample(80)
    for _ in range(3):
        sample(50,1700)
    assert events()==['quality_high','quality_recovery','quality_high']
    assert db.execute("SELECT kind FROM pro_incidents WHERE status='open'",fetch='one')['kind']=='quality_response'
    assert db.get_server_by_id(sid)['last_status']=='Online'


def test_flapping_counts_confirmed_outages_without_duplicate_notifications(isolated_database):
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    db.execute("""INSERT INTO servers(id,owner_id,name,ip) VALUES
        (1,901,'A','192.0.2.1'),(2,901,'B','192.0.2.2')""")
    pro=ProStore(db)
    def cycle(sid):
        for signal in (False,None,False,False,False,True,True):
            pro.record_server_observation(901,sid,signal,2,'Fixture')
    cycle(2)
    cycle(1)
    db.execute("UPDATE pro_incidents SET opened_at=NOW()-INTERVAL '16 minutes' WHERE resource_id=1")
    for _ in range(3):
        cycle(1)
    rows=db.execute('SELECT message FROM pro_notification_outbox ORDER BY id',fetch='all')
    assert len(rows)==10
    assert all('ارتباط ناپایدار' not in r['message'] for r in rows[:-2])
    assert all('3 قطعی تأییدشده' in r['message'] for r in rows[-2:])
    assert db.execute("SELECT count(*) n FROM pro_incidents WHERE title LIKE 'ارتباط ناپایدار%%'",fetch='one')['n']==1


def test_large_fleet_rotation_does_not_expire_agent_failures(isolated_database):
    import cronjobs
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) SELECT i,'Fixture' FROM generate_series(901,996) i")
    db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        SELECT '192.0.2.'||i,22,8080,'fixture','fixture' FROM generate_series(1,96) i""")
    db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id)
        SELECT 900+row_number() OVER(ORDER BY id),'Edge',ip,22,8080,id FROM agent_nodes""")
    for turn in range(3):
        seen=set()
        for _ in range(6):
            db.execute("UPDATE pro_job_cursors SET updated_at=NOW()-INTERVAL '10 seconds' WHERE name='quick_heartbeat'")
            rows=cronjobs._heartbeat_candidates(db)
            assert len(rows)==16
            for row in rows:
                seen.add(row['id'])
                row['ssh_reachable']=True
                cronjobs._store_heartbeat(db,row,None)
        assert len(seen)==96
        assert db.execute("SELECT count(*) n FROM pro_notification_outbox WHERE event_type='agent_down'",fetch='one')['n']==(96 if turn==2 else 0)
        db.execute("UPDATE servers SET quick_agent_at=quick_agent_at-INTERVAL '60 seconds'")


def test_dns_errors_separate_from_service_health(isolated_database,monkeypatch):
    import socket
    import service_probes as probes
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    from service_monitor import ServiceStore
    from service_jobs import claim_notifications,mark_notification
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    store=ServiceStore(ProStore(db))
    store.create(901,901,'Fixture','http','https://fixture.invalid',interval=300)
    def fail(*args,**kwargs):
        raise socket.gaierror(socket.EAI_AGAIN,'sensitive fixture')
    monkeypatch.setattr(probes.socket,'getaddrinfo',fail)
    dns=probes.check('http','https://fixture.invalid')
    assert dns.detail=='DNS temporary failure'
    assert probes.check('tcp','fixture.invalid:443')==dns
    def row():
        return db.execute('SELECT * FROM pro_services',fetch='one')
    healthy=probes.ProbeResult(True,20,'HTTP 200')
    store.record(row(),healthy)
    stale=row()
    import asyncio,monitor_fleet,regional_monitor
    monkeypatch.setattr(monitor_fleet,'available_relay_nodes',lambda *args,**kwargs:[])
    assert asyncio.run(regional_monitor.check_regions(db,stale,dns))==dns
    central=db.execute("SELECT ok,diagnostics FROM sonar_service_regions WHERE region='central'",fetch='one')
    assert central['ok'] is None and central['diagnostics']['dns_resolved'] is False
    for _ in range(3):
        store.record(row(),dns)
    store.record(stale,healthy)
    assert row()['status']=='up' and row()['fail_count']==0
    assert db.execute('SELECT count(*) n FROM pro_service_history',fetch='one')['n']==1
    assert db.execute('SELECT kind FROM pro_incidents',fetch='one')['kind']=='dns'
    store.record(row(),probes.ProbeResult(False,None,'Probe timeout'))
    assert not db.execute("SELECT 1 FROM pro_incidents WHERE status='resolved'",fetch='one')
    store.record(row(),probes.ProbeResult(False,45,'HTTP 503',{'dns_resolved':True}))
    assert row()['fail_count']==1
    down,=claim_notifications(db)
    assert down['event_type']=='service_dns_failure'
    assert not claim_notifications(db)
    mark_notification(db,down['id'],'sent')
    up,=claim_notifications(db)
    assert up['event_type']=='service_dns_recovery'
    assert db.execute("SELECT status FROM pro_incidents",fetch='one')['status']=='resolved'


def test_periodic_icmp_consent_and_loss(isolated_database,monkeypatch):
    import network_diagnostics as diag
    import ip_reputation
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from control_api import policy_router
    from pro_store import ProStore
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture'),(902,'Other')")
    aid=db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_cert_pem,agent_token)
        VALUES('192.0.2.1',22,8080,'fixture','fixture') RETURNING id""",fetch='one')['id']
    sid=db.execute("""INSERT INTO servers(owner_id,ip,port,ws_port,agent_id,name,last_status)
        VALUES(901,'192.0.2.1',22,8080,%s,'Edge','Online') RETURNING id""",(aid,),fetch='one')['id']
    async def guarded(fn):
        return fn()
    uid=901
    app=FastAPI()
    app.include_router(policy_router(ProStore(db),lambda:uid,guarded))
    url=f'/api/control/servers/{sid}/icmp'
    data=dict(enabled=True,target='192.0.2.1',confirmed=True)
    calls=[]
    def probe(ip,**kwargs):
        calls.append(ip)
        return True,dict(target=ip,complete=probe.complete,nodes=[
            dict(state='reachable',other=0,received=4-probe.lost,timeouts=probe.lost) for _ in range(3)])
    monkeypatch.setattr(diag,'query_ping',probe)
    def due():
        db.execute("UPDATE sonar_icmp_policy SET due=NOW()-INTERVAL '1 second'")
        job,=diag.claim_icmp(db)
        assert not diag.claim_icmp(db)
        return job
    with TestClient(app) as client:
        assert not diag.claim_icmp(db)
        assert client.put(url,json=data).status_code==400
        monkeypatch.setattr(ip_reputation,'public_ip',lambda x:x)
        monkeypatch.setattr(diag,'public_ip',lambda x:x)
        uid=902
        assert client.put(url,json=data).status_code==404
        uid=901
        assert client.put(url,json=dict(data,confirmed=False)).status_code==400
        assert client.put(url,json=dict(data,target='192.0.2.2')).status_code==400
        assert client.put(url,json=data).status_code==200
        job=due()
        assert client.put(url,json={'enabled':False}).status_code==200
        diag.check_icmp(db,job)
        assert not calls
        assert client.put(url,json=data).status_code==200
        for complete,lost in [(True,2),(False,2),(True,2)]:
            probe.complete,probe.lost=complete,lost
            diag.check_icmp(db,due())
        assert not db.execute('SELECT id FROM pro_notification_outbox',fetch='one')
        for lost in (2,2,0,0):
            probe.lost=lost
            diag.check_icmp(db,due())
        assert client.get(url).json()['loss']==0
        assert [r['event_type'] for r in db.execute('SELECT event_type FROM pro_notification_outbox ORDER BY id',fetch='all')]==['quality_high','quality_recovery']
        assert db.get_server_by_id(sid)['last_status']=='Online'
        def revoke_during_request(ip,**kwargs):
            assert client.put(url,json={'enabled':False}).status_code==200
            assert client.put(url,json=data).status_code==200
            return probe(ip,**kwargs)
        monkeypatch.setattr(diag,'query_ping',revoke_during_request)
        diag.check_icmp(db,due())
        assert client.get(url).json()['measured'] is None
        db.execute("UPDATE servers SET ip='192.0.2.2' WHERE id=%s",(sid,))
        assert not client.get(url).json()['enabled']


def test_scheduled_speed_drop_and_recovery_are_scoped(isolated_database):
    from config_alerts import AlertSettings,consume_metrics,save_settings,settings,delivery_policy
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    cid=db.execute("""INSERT INTO tunnel_configs(owner_id,type,name,link)
        VALUES(901,'single','Fixture','fixture.invalid') RETURNING id""",fetch='one')['id']
    pro=ProStore(db)
    assert not settings(db,901)['speed_checks']
    prefs=AlertSettings(speed_checks=True,scheduled=True).model_dump()
    save_settings(pro,901,901,prefs)
    def measure(values,region='scheduled:1'):
        for v in values:
            pro.record_metric(901,cid,region,True,40,2,v,None)
        consume_metrics(db)
    measure([100,98,100,104,300,20,None,30])
    measure([10,15],'scheduled:2')
    assert not db.execute('SELECT id FROM pro_notification_outbox',fetch='one')
    measure([20,30,35,85,91,92])
    events=db.execute('SELECT * FROM pro_notification_outbox ORDER BY id',fetch='all')
    assert len(events)==2 and all(x['event_type']=='config_speed' for x in events)
    assert 'افت سرعت' in events[0]['message'] and 'بازیابی' in events[1]['message']
    save_settings(pro,901,901,dict(prefs,speed_checks=False))
    assert not delivery_policy(db,901,'config_speed',events[0]['event_key'])[0]


def test_quality_streak_respects_large_fleet_rotation(isolated_database):
    import cronjobs
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    aid=db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        VALUES('192.0.2.1',22,8080,'fixture','fixture') RETURNING id""",fetch='one')['id']
    srv=db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id,last_status)
        VALUES(901,'Edge','192.0.2.1',22,8080,%s,'Online') RETURNING *""",(aid,),fetch='one')
    def sample(age):
        db.execute("UPDATE servers SET quick_agent_at=quick_agent_at-%s*INTERVAL '1 second'",(age,))
        db.execute("UPDATE pro_job_cursors SET updated_at=NOW()-INTERVAL '10 seconds'")
        db.execute("UPDATE pro_server_monitor_state SET last_checked_at=NOW()-INTERVAL '10 seconds'")
        row,=cronjobs._heartbeat_candidates(db)
        row.update(fleet_size=160,timing={'rtt_ms':350})
        cronjobs._store_heartbeat(db,row,True)
        return db.execute("SELECT path_quality FROM servers",fetch='one')['path_quality']['rtt']
    assert [sample(age) for age in (0,100,150,100,100)]==[1,2,1,2,3]
    assert db.execute("SELECT count(*) n FROM pro_notification_outbox WHERE event_type='quality_high'",fetch='one')['n']==1


def test_dns_recovery_requires_same_region(isolated_database,monkeypatch):
    import asyncio,monitor_fleet,regional_monitor,ws_client
    from schema_migrations import run_startup_migrations
    from pro_store import ProStore
    from service_monitor import ServiceStore
    from service_probes import ProbeResult
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    store=ServiceStore(ProStore(db))
    store.create(901,901,'Fixture','http','https://fixture.invalid')
    nodes=[dict(location_type=r,ip=f'192.0.2.{i}',id=i,ws_port=8080) for i,r in enumerate(('ir','ext'),1)]
    monkeypatch.setattr(monitor_fleet,'available_relay_nodes',lambda *a,**k:nodes)
    monkeypatch.setattr(db,'get_agent_transport',lambda *a:('fixture','fixture'))
    failing={'192.0.2.1','192.0.2.2'}
    async def request(ip,*a,**k):
        if ip in failing:
            return dict(ok=False,latency_ms=12,detail='DNS temporary failure',diagnostics={'dns_resolved':False})
        return dict(ok=True,latency_ms=20,detail='HTTP 200')
    monkeypatch.setattr(ws_client.GLOBAL_WS_POOL,'request',request)
    def tick():
        item=db.execute('SELECT * FROM pro_services',fetch='one')
        probes={'central':ProbeResult(True,20,'HTTP 200')}
        result=asyncio.run(regional_monitor.check_regions(db,item,probes['central'],regional=probes))
        store.record(item,result,regional=probes)
        return {r['kind'] for r in db.execute("SELECT kind FROM pro_incidents WHERE status='open'",fetch='all')}
    assert not tick()
    assert tick()=={'dns_ir','dns_ext'}
    iran=nodes.pop(0)
    failing.clear()
    assert tick()=={'dns_ir'}
    assert db.execute('SELECT status FROM pro_services',fetch='one')['status']=='up'
    nodes.append(iran)
    assert not tick()
    assert db.execute('SELECT count(*) n FROM pro_notification_outbox',fetch='one')['n']==4
    assert not db.execute('SELECT 1 FROM sonar_service_regions WHERE ok IS NULL AND latency_ms IS NOT NULL',fetch='one')


def test_coverage_does_not_replace_health_or_repeat(isolated_database):
    from schema_migrations import run_startup_migrations
    from config_alerts import record_coverage,delivery_policy
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture')")
    db.execute("INSERT INTO config_alert_settings(owner_id,scheduled) VALUES(901,TRUE)")
    row=db.execute("""INSERT INTO tunnel_configs(owner_id,type,name,link,last_status,monitoring_enabled)
        VALUES(901,'single','Fixture','fixture.invalid','OK',TRUE) RETURNING id,config_revision""",fetch='one')
    for _ in range(4):record_coverage(db,901,row,False)
    event,=db.execute('SELECT * FROM pro_notification_outbox',fetch='all')
    assert event['event_type']=='config_unmeasured'
    def allow():
        return delivery_policy(db,901,event['event_type'],event['event_key'])[0]
    assert allow()
    assert db.execute('SELECT last_status FROM tunnel_configs',fetch='one')['last_status']=='OK'
    assert not db.execute('SELECT 1 FROM pro_metrics',fetch='one')
    record_coverage(db,901,row,True)
    assert not allow()
    assert db.execute('SELECT event_type FROM pro_notification_outbox ORDER BY id DESC',fetch='one')['event_type']=='config_measured'
    db.execute("UPDATE tunnel_configs SET link='updated.invalid'")
    for _ in range(3):record_coverage(db,901,row,False)
    assert db.execute('SELECT count(*) n FROM pro_notification_outbox',fetch='one')['n']==2


def test_maintenance_revalidates_and_preserves_private_agent(isolated_database,monkeypatch):
    import asyncio,core,monitor_fleet as fleet,database,settings
    from agent_inventory import bundle_fingerprint
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("UPDATE sonar_installation SET admin_id=901 WHERE id=1")
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'Fixture'),(902,'Other')")
    aid=db.execute("""INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token,agent_cert_pem)
        VALUES('192.0.2.1',22,8080,'fixture','fixture') RETURNING id""",fetch='one')['id']
    sid=db.execute("""INSERT INTO servers(owner_id,name,ip,port,ws_port,agent_id)
        VALUES(901,'Edge','192.0.2.1',22,8080,%s) RETURNING id""",(aid,),fetch='one')['id']
    build=bundle_fingerprint(ROOT)
    with pytest.raises(ValueError):fleet.queue_installs(db,901,[sid],'stored','bad')
    with pytest.raises(PermissionError):fleet.queue_installs(db,902,[sid],'stored',build)
    monkeypatch.setattr(settings,'SUPER_ADMIN_ID',901)
    monkeypatch.setattr(database,'Database',lambda:db)
    monkeypatch.setattr(core.sec,'decrypt',lambda x:'fixture')
    monkeypatch.setattr(core.ServerMonitor,'install_agent_service',lambda *a,**k:(True,'fixture'))
    async def stats(*a,**k):
        return dict(status='Online',cpu=1,capabilities={'xray_ready':True},agent_version=settings.PROJECT_VERSION,
                    agent_protocol=2,agent_build=build,disk_build=stats.disk)
    monkeypatch.setattr(core.ServerMonitor,'ws_send_command',stats)
    for stats.disk,state in [('broken','needs_review'),(build,'completed')]:
        ident,=fleet.queue_installs(db,901,[sid],'stored',build)
        assert fleet.queue_installs(db,901,[sid],'stored',build)==[ident]
        asyncio.run(fleet.fleet_install_job(None))
        assert db.execute('SELECT state FROM monitor_fleet_install_jobs WHERE id=%s',(ident,),fetch='one')['state']==state
        assert not db.execute('SELECT 1 FROM monitor_fleet_nodes',fetch='one')


def test_delete_and_readd_shared_endpoint(isolated_database):
    import psycopg2
    from schema_migrations import run_startup_migrations
    db,_=isolated_database
    run_startup_migrations(db)
    db.execute("INSERT INTO users(user_id,full_name) VALUES(901,'A'),(902,'B')")
    def add(uid):
        return db.execute("INSERT INTO servers(owner_id,name,ip,port,ws_port) VALUES(%s,'test','192.0.2.99',22,8080) RETURNING id",(uid,),fetch='one')['id']
    a,b=add(901),add(902)
    db.execute("INSERT INTO agent_nodes(ip,ssh_port,ws_port,agent_token) VALUES('192.0.2.99',22,8080,'synthetic')")
    db.execute("INSERT INTO server_stats(server_id,cpu) VALUES(%s,1),(%s,2)",(a,b))
    db.execute("INSERT INTO monitor_fleet_install_jobs(server_id,requested_by,requested_port,state) VALUES(%s,901,8080,'running')",(a,))
    with pytest.raises(psycopg2.errors.ObjectInUse):
        db.delete_server(a,901)
    db.execute("UPDATE monitor_fleet_install_jobs SET state='queued'")
    db.delete_server(a,901)
    def count(table):
        return db.execute('SELECT count(*) n FROM '+table,fetch='one')['n']
    assert count('agent_nodes')==count('server_stats')==1 and not count('monitor_fleet_install_jobs')
    db.execute("DELETE FROM servers WHERE id=%s AND owner_id=902",(b,))
    assert not count('agent_nodes') and not count('server_stats')
    assert add(901)>b and not count('agent_nodes')
