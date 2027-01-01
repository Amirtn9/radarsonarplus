"""Admin-owned approved Agents are platform infrastructure, not customer-owned shares."""
import asyncio
from datetime import datetime, timezone

import monitor_fleet


def healthy_node(server_id, owner_id, *, admin_only=False):
    return {
        'id': server_id,
        'owner_id': owner_id,
        'name': f'Agent {server_id}',
        'ip': f'192.0.2.{server_id}',
        'ws_port': 25000,
        'location_type': 'ir',
        'enabled': True,
        'approved_by': 999,
        'offered_by': owner_id,
        'tls_enrolled': True,'token_configured': True,
        'admin_only': admin_only,
        'route_priority': 10,
        'latency_ms': 40,
        'cpu_pct': 20,
        'last_probe_ok': True,
        'last_probe_at': datetime.now(timezone.utc),
        'inflight': 0,
        'completed_tests': 10,
        'successful_tests': 10,
    }


class WorkspaceDB:
    def __init__(self, rows):
        self.rows = rows

    def workspace_owner(self, user_id):
        return user_id

    def execute(self, sql, args=None, fetch='all'):
        if 'SELECT strategy FROM monitor_fleet_policy' in sql:
            return {'strategy': 'balanced'}
        return self.rows


def test_probe_pool_includes_admin_infrastructure_and_keeps_private_agents_hidden():
    platform = healthy_node(5, 999, admin_only=True)
    private = healthy_node(6, 8, admin_only=True)
    customer = healthy_node(7, 7, admin_only=True)
    db = WorkspaceDB([platform, private, customer])

    selected = monitor_fleet.available_probe_nodes(db, 999, 7)

    assert {row['id'] for row in selected} == {5, 7}
    assert selected[0]['owner_id'] == 999


def test_relay_pool_accepts_admin_infrastructure_but_filters_private_admin_only_agents():
    platform = healthy_node(5, 999, admin_only=True)
    private = healthy_node(6, 8, admin_only=True)
    for row in (platform, private):
        row.update(port=22, relay_ready=True, tls_enrolled=True,
                   token_configured=True, relay_failure_until=None)
    db = WorkspaceDB([platform, private])

    selected = monitor_fleet.available_relay_nodes(db, 999, user_id=7)

    assert [row['id'] for row in selected] == [5]


def test_probe_labels_mask_other_owners_and_admin_infrastructure():
    assert monitor_fleet.probe_node_label(7, healthy_node(5, 999, admin_only=True), 999) == \
        'ir:platform:5'
    assert monitor_fleet.probe_node_label(7, healthy_node(6, 8), 999) == 'ir:shared:6'
    assert monitor_fleet.probe_node_label(7, healthy_node(7, 7), 999) == 'ir:Agent 7:7'


class Cursor:
    def __init__(self):
        self.sql = ''
        self.args = None
        self.queries = []

    def execute(self, sql, args=None):
        self.sql = sql
        self.args = args
        self.queries.append((sql, args))

    def fetchone(self):
        if 'SELECT strategy FROM monitor_fleet_policy' in self.sql:
            return {'strategy': 'balanced'}
        if 'SELECT s.id,s.name,s.ip,s.ws_port,s.owner_id,s.location_type FROM monitor_fleet_nodes' in self.sql:
            return {'id': 5, 'owner_id': 999, 'ip': '192.0.2.5', 'ws_port': 25000}
        return None

    def fetchall(self):
        return [healthy_node(5, 999, admin_only=True)]


def test_single_config_monitor_selector_accepts_approved_admin_agent():
    cursor = Cursor()

    result = monitor_fleet.select_monitor_in_cursor(cursor, 7, 999)

    assert result['id'] == 5
    node_query, params = next(
        (sql, args) for sql, args in cursor.queries
        if 'FROM monitor_fleet_nodes f JOIN servers s' in sql
    )
    assert 'f.approved_by=%s' in node_query and 'f.offered_by=s.owner_id' in node_query
    assert 'a.agent_cert_pem' in node_query and 'a.agent_token' in node_query
    assert params == (999,7,999)


def test_scheduled_probe_uses_the_same_approved_platform_pool(monkeypatch):
    import pro_jobs

    platform = healthy_node(5, 999, admin_only=True)
    monkeypatch.setattr(pro_jobs, '_snapshot', lambda: [7])
    monkeypatch.setattr(pro_jobs.store.db, 'check_access', lambda _uid: (True, None))
    monkeypatch.setattr(pro_jobs, '_select_configs',
                        lambda _uid: [{'id': 10, 'link': 'synthetic', 'config_revision': 1}])
    monkeypatch.setattr(monitor_fleet, 'available_probe_nodes',
                        lambda *_args: [platform])
    monkeypatch.setattr(pro_jobs, '_rotate_monitors', lambda _uid, rows: rows[:1])
    seen = []

    async def do_probe(uid, config, monitor, *_args, **_kwargs):
        seen.append((uid, config['id'], monitor['id']))

    monkeypatch.setattr(pro_jobs, '_do_probe', do_probe)
    asyncio.run(pro_jobs.multi_probe_job(None))

    assert seen == [(7, 10, 5)]


def test_probe_and_relay_reject_wrong_approver_missing_offer_missing_tls_and_stale():
    from datetime import timedelta
    from ssh_relay import eligible_relay_nodes
    base=healthy_node(1,999,admin_only=True)
    base.update(port=22,relay_ready=True)
    valid_shared=dict(healthy_node(2,8),relay_ready=True)
    bad=[
        dict(base,id=3,enabled=False),
        dict(base,id=4,approved_by=123),
        dict(valid_shared,id=5,offered_by=99),
        dict(valid_shared,id=6,admin_only=True),
        dict(base,id=7,tls_enrolled=False),
        dict(base,id=8,token_configured=False),
        dict(base,id=9,last_probe_at=datetime.now(timezone.utc)-timedelta(minutes=6)),
        dict(base,id=10,last_probe_ok=None),
    ]
    db=WorkspaceDB([base,valid_shared,*bad])
    assert {r['id'] for r in monitor_fleet.available_probe_nodes(db,999,7)}=={1,2}
    assert {r['id'] for r in eligible_relay_nodes(db,999,user_id=7)}=={1,2}
    assert {r['id'] for r in monitor_fleet.available_probe_nodes(db,999,999)}=={1,2}


def test_no_legacy_fallback_when_approval_is_unavailable():
    class Empty(Cursor):
        def fetchall(self):return [dict(healthy_node(5,999,admin_only=True),enabled=False)]
    c=Empty()
    assert monitor_fleet.select_monitor_in_cursor(c,7,999) is None
    assert not any('is_monitor_node=1' in sql for sql,_ in c.queries)


def test_customer_reports_hide_name_and_ip_even_when_shared_name_contains_ip():
    n=dict(healthy_node(1,999,admin_only=True),name='restricted fixture 192.0.2.1')
    label=monitor_fleet.probe_node_display(7,n,999)
    assert '192.0.2.1' not in label and 'restricted fixture' not in label
    assert monitor_fleet.probe_node_display(999,n,999)==n['name']


def test_manual_probe_discards_changed_revision(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import pro_handlers,pro_jobs
    from tunnel_logic import tunnel_manager
    from user_errors import UserError
    monitor=healthy_node(5,999,admin_only=True)
    db=SimpleNamespace(execute=lambda *a,**k:{'id':10,'link':'fixture','config_revision':7})
    monkeypatch.setattr(pro_handlers,'store',SimpleNamespace(db=db,require=lambda *a,**k:None))
    monkeypatch.setattr(pro_handlers,'owned_context',lambda *a:7)
    monkeypatch.setattr(pro_handlers,'SUPER_ADMIN_ID',999)
    monkeypatch.setattr(pro_handlers,'_LAST_ACTION',{})
    # Simulate the low monotonic clock that caused the CI failure.
    monkeypatch.setattr(pro_handlers,'time',SimpleNamespace(monotonic=lambda:0.1))
    monkeypatch.setattr(monitor_fleet,'available_probe_nodes',lambda *a:[monitor])
    monkeypatch.setattr(tunnel_manager,'_test_via_ws',AsyncMock(return_value=(True,{'status':'OK','ping':20,'jitter':1})))
    display=AsyncMock();monkeypatch.setattr(pro_handlers,'display',display)
    def record(*args,expected_revision):
        assert expected_revision==7
        raise UserError('CONFIG_CHANGED_DURING_PROBE')
    monkeypatch.setattr(pro_jobs,'_record',record)
    asyncio.run(pro_handlers.probe(SimpleNamespace(effective_user=SimpleNamespace(id=7)),SimpleNamespace(args=['10'])))
    assert 'نتیجه قدیمی ذخیره نشد' in display.call_args.args[1]
    asyncio.run(pro_handlers.probe(SimpleNamespace(effective_user=SimpleNamespace(id=7)),SimpleNamespace(args=['10'])))
    assert '۶۰ ثانیه' in display.call_args.args[1]


def test_regular_user_selects_foreign_platform_agent_when_iran_unavailable():
    class ExternalCursor(Cursor):
        def fetchall(self):
            return [dict(healthy_node(5,999,admin_only=True),location_type='ext'),
                    dict(healthy_node(6,999,admin_only=True),last_probe_ok=False)]
    c=ExternalCursor()
    assert monitor_fleet.select_monitor_in_cursor(c,7,999)['id']==5
    assert all("s.location_type='ir'" not in query for query,_args in c.queries)
    assert c.queries[-1][1]==(999,7,999,5)


def test_user_can_register_untested_single_without_any_agent(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from bot_logic_mod import tunnels

    @contextmanager
    def connection():
        yield Mock(),Mock()
    execute=Mock(return_value={'id':22})
    monkeypatch.setattr(tunnels,'db',SimpleNamespace(get_connection=connection,execute=execute))
    monkeypatch.setattr(tunnels,'shared_uid',lambda update:7)
    monkeypatch.setattr(tunnels,'select_monitor_in_cursor',lambda *args:None)
    monkeypatch.setattr(tunnels,'spawn_background',lambda context,coro:asyncio.create_task(coro))
    monkeypatch.setattr(tunnels,'USER_ACTIVE_TASKS',{})
    request=AsyncMock()
    monkeypatch.setattr(tunnels.ServerMonitor,'agent_request',request)
    status=SimpleNamespace(edit_text=AsyncMock(),reply_text=AsyncMock())
    update=SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock(return_value=status)))
    link='vless://00000000-0000-4000-8000-000000000001@192.0.2.10:443'
    async def run():
        await tunnels.handle_single_config_auto(update,SimpleNamespace(),link)
        await tunnels.USER_ACTIVE_TASKS[7]
    asyncio.run(run())
    request.assert_not_awaited()
    sql,params=execute.call_args.args
    assert "'Pending',NULL" in sql and params[:2]==(7,link)
    assert 'در انتظار تست' in status.edit_text.call_args.args[0]


def test_admin_inventory_shows_private_but_does_not_authorize_private_server():
    rows=[
        dict(healthy_node(1,999),owned_by_admin=True,owner_opted_in=False,enabled=None),
        dict(healthy_node(2,8),owned_by_admin=False,owner_opted_in=True),
        dict(healthy_node(3,8),owned_by_admin=False,owner_opted_in=False,enabled=None),
        dict(healthy_node(4,999),owned_by_admin=True,owner_opted_in=False,tls_enrolled=False),
    ]
    listed=monitor_fleet.admin_fleet_inventory(WorkspaceDB(rows),999)
    assert {r['id'] for r in listed}=={1,2,3,4}
    assert {r['id'] for r in listed if r['activation_allowed']}=={1,2}


def test_legacy_subscription_entry_uses_same_named_registration_flow(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bot_logic_mod import configs
    context=SimpleNamespace(user_data={})
    update=SimpleNamespace(message=SimpleNamespace(text='https://example.test/fixture',reply_text=AsyncMock()))
    result=asyncio.run(configs.process_sub_link(update,context))
    assert result==configs.GET_SUB_NAME
    assert context.user_data['temp_sub_link']=='https://example.test/fixture'
    update.message.reply_text.assert_awaited_once()


def test_subscription_registration_db_failure_is_safe_and_does_not_probe(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock,Mock
    import psycopg2
    from tunnel_logic import TunnelLogic
    logic=TunnelLogic()
    logic.db=SimpleNamespace(workspace_owner=lambda _:7)
    register=Mock(side_effect=psycopg2.OperationalError('synthetic sensitive value'))
    monitor=Mock()
    monkeypatch.setattr(logic,'_register_sub_source',register)
    monkeypatch.setattr(logic,'_get_active_monitor',monitor)
    status=SimpleNamespace(edit_text=AsyncMock())
    update=SimpleNamespace(effective_user=SimpleNamespace(id=7),
        message=SimpleNamespace(text='fixture',reply_text=AsyncMock(return_value=status)))
    asyncio.run(logic.finalize_sub_adding(update,SimpleNamespace(),'https://example.test/fixture'))
    monitor.assert_not_called()
    msg=status.edit_text.call_args.args[0]
    assert 'دیتابیس' in msg and 'synthetic sensitive value' not in msg


def test_subscription_saved_before_agent_lookup_failure(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock,Mock
    import psycopg2
    from tunnel_logic import TunnelLogic
    logic=TunnelLogic()
    logic.db=SimpleNamespace(workspace_owner=lambda _:7)
    monkeypatch.setattr(logic,'_register_sub_source',Mock(return_value=22))
    monkeypatch.setattr(logic,'_get_active_monitor',Mock(side_effect=psycopg2.OperationalError('fixture')))
    mark=AsyncMock()
    monkeypatch.setattr(logic,'_refresh_state',mark)
    status=SimpleNamespace(edit_text=AsyncMock())
    update=SimpleNamespace(effective_user=SimpleNamespace(id=7),
        message=SimpleNamespace(text='fixture',reply_text=AsyncMock(return_value=status)))
    asyncio.run(logic.finalize_sub_adding(update,SimpleNamespace(),'https://example.test/fixture'))
    mark.assert_awaited_once_with(7,22,'waiting_agent')
    assert 'اشتراک ذخیره شد' in status.edit_text.call_args.args[0]
