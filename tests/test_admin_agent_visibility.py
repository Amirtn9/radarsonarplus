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
        if 'SELECT * FROM servers WHERE id=%s' in self.sql:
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
    assert 'OR (s.owner_id=%s AND f.enabled=TRUE AND f.approved_by IS NOT NULL)' in node_query
    assert params == (7, 999, 7, 999)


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
