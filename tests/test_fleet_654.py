"""Boundaries for additive multi-agent pool and web login; offline deterministic tests."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import asyncio
import pytest
import httpx
from fastapi import FastAPI, HTTPException
from monitor_fleet import POLICIES, score, choose, available, queue_installs
from web_login import valid_token, identify, redeem, logout
from fleet_api import make_router


def fresh(id,latency=40,cpu=20,enabled=True,approved=999,owner=7):
    return {'id':id,'latency_ms':latency,'cpu_pct':cpu,'enabled':enabled,
            'approved_by':approved,'owner_id':owner,'last_probe_ok':True,
            'last_probe_at':datetime.now(timezone.utc)}


def test_no_selection_without_approved_and_recent_health():
    assert choose([fresh(1,approved=None),fresh(2,enabled=False)]) is None
    assert choose([dict(fresh(1),last_probe_at=datetime.now(timezone.utc)-timedelta(minutes=7))]) is None
    assert choose([dict(fresh(1),last_probe_ok=False)]) is None
    assert choose([fresh(1,30,90),fresh(2,60,12)],'latency')['id']==1
    assert choose([fresh(1,30,90),fresh(2,60,12)],'load')['id']==2
    assert choose([fresh(1,40,None),fresh(2,60,10)],'balanced')['id']==2
    assert len(POLICIES)==3

class ListingDB:
    def workspace_owner(self,user):return int(user)
    def execute(self,sql,args=None,fetch='all'):
        return [dict(fresh(1,owner=7),name='Mine',ip='8.8.8.8',ws_port=50000,
                     location_type='ir',last_cpu=11,last_agent_status='ready',last_checked_at=None,
                     error_code=None),
                dict(fresh(2,owner=999,approved=None),name='Unapproved',ip='1.1.1.1',ws_port=50002,
                     location_type='ir',last_cpu=11,last_agent_status='ready',last_checked_at=None,
                     error_code=None),
                dict(fresh(3,owner=999),admin_only=True,name='Admin platform Agent',ip='1.2.3.4',ws_port=50001,
                     location_type='ir',last_cpu=11,last_agent_status='ready',last_checked_at=None,
                     error_code=None),
                dict(fresh(4,owner=8),admin_only=True,name='Private Agent',ip='1.2.3.5',ws_port=50003,
                     location_type='ir',last_cpu=11,last_agent_status='ready',last_checked_at=None,
                     error_code=None)]

def test_other_users_pending_offers_not_disclosed():
    mine=available(ListingDB(),999,7)
    assert {r['id'] for r in mine}=={1,3}
    admin=available(ListingDB(),999,999)
    assert {r['id'] for r in admin}=={1,2,3,4}


def test_admin_only_platform_agent_is_shared_but_other_owner_private_agent_is_not():
    rows=available(ListingDB(),999,7)
    assert next(row for row in rows if row['id']==3)['admin_only'] is True
    assert 4 not in {row['id'] for row in rows}

@pytest.mark.parametrize('bad', ['1'*129, 'ą'*32, 'a b'*20,'../../../etc/shadow','',None])
def test_session_accepts_only_urlsafe_tokens(bad):
    assert not valid_token(bad)
    assert redeem(SimpleNamespace(),bad) is None
    assert identify(SimpleNamespace(),bad) is None
    logout(SimpleNamespace(),bad)


def test_port_diagnostics_reject_private_ips_before_network():
    class FakeDB:
        def workspace_owner(self,u):return u
        def execute(self,*args,**kwargs):return {'ip':'127.0.0.1','ws_port':8080,'id':4,'owner_id':5}
    async def actor():return 5
    async def guarded(fn,*args,**kwargs):return fn(*args,**kwargs)
    api=FastAPI();api.include_router(make_router(SimpleNamespace(db=FakeDB()),actor,guarded,999))
    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url='http://test') as c:
            return await c.post('/api/fleet/diagnose',json={'server_id':4})
    r=asyncio.run(call())
    assert r.status_code==400
    assert 'public numeric IP' in r.text


def test_fleet_install_requires_admin_before_query():
    async def actor():return 5
    async def guarded(fn,*args,**kwargs):raise AssertionError('Must not access DB')
    api=FastAPI();api.include_router(make_router(SimpleNamespace(db=object()),actor,guarded,999))
    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url='http://test') as c:
            return await c.post('/api/fleet/install',json={'server_ids':[2],'port_mode':'automatic','confirmed':True})
    assert asyncio.run(call()).status_code==403


def test_site_operations_validate_without_touching_database():
    from web_operations import make_router as web_router
    async def actor():return 3
    async def guarded(fn,*a,**kw):raise AssertionError('Cannot run unvalidated input')
    app=FastAPI();app.include_router(web_router(SimpleNamespace(db=object()),actor,guarded,999))
    async def checks():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://localhost') as c:
            no_ip=await c.post('/api/operations/server',json={'name':'Iran','ip':'127.0.0.1','port':22,
                'username':'ubuntu','password':'test','location_type':'ir','ws_port':25000})
            no_link=await c.post('/api/operations/config',json={'name':'Something','link':'javascript:alert(1)'})
            mismatch=await c.post('/api/operations/server/5/delete',json={'confirm_id':6,'confirm_name':'test'})
            return no_ip,no_link,mismatch
    results=asyncio.run(checks())
    assert [r.status_code for r in results]==[400,400,400]


def _heartbeat_fixture(monkeypatch):
    from unittest.mock import Mock, AsyncMock
    import database, settings, monitor_fleet, agent_traffic
    from core import ServerMonitor
    db=Mock()
    db.execute.return_value={'last_server_id':0}
    monkeypatch.setattr(settings,'SUPER_ADMIN_ID',999)
    monkeypatch.setattr(database,'Database',lambda:db)
    monkeypatch.setattr(monitor_fleet,'relay_candidates',lambda *args:[
        {'id':1,'ip':'192.0.2.1','ws_port':12345,'enabled':True,'approved_by':999}])
    sample=Mock()
    record=Mock()
    send=AsyncMock()
    monkeypatch.setattr(agent_traffic,'record_sample',sample)
    monkeypatch.setattr(monitor_fleet,'record_probe',record)
    monkeypatch.setattr(ServerMonitor,'ws_send_command',send)
    return db,record,send,sample


def test_heartbeat_db_write_failure_is_not_agent_timeout(monkeypatch):
    import psycopg2
    from monitor_fleet import fleet_heartbeat_job
    db,record,send,sample=_heartbeat_fixture(monkeypatch)
    send.return_value={'status':'Online','cpu':12,'capabilities':{'xray_ready':True,'ssh_relay':True}}
    record.side_effect=psycopg2.OperationalError('synthetic persistence failure')
    asyncio.run(fleet_heartbeat_job(None))
    record.assert_called_once()
    assert record.call_args.args[2] is True
    sample.assert_not_called()


@pytest.mark.parametrize('outcome,expected',[
    ({'error':'timeout'},'WSS_TIMEOUT'),
    ({'error':'invalid_json'},'WSS_VERIFICATION_FAILED'),
    ({'error':'transport unavailable','error_code':'AGENT_TRANSPORT_LOOKUP_UNAVAILABLE'},None),
])
def test_heartbeat_distinguishes_timeout_invalid_response_and_local_db_failure(monkeypatch,outcome,expected):
    from monitor_fleet import fleet_heartbeat_job
    db,record,send,sample=_heartbeat_fixture(monkeypatch)
    send.return_value=outcome
    asyncio.run(fleet_heartbeat_job(None))
    if expected is None:
        record.assert_not_called()
    else:
        record.assert_called_once_with(db,1,False,None,None,expected,None)
    sample.assert_not_called()


def test_fleet_install_database_claim_failure_does_not_start_or_repeat_install(monkeypatch):
    import psycopg2
    from unittest.mock import Mock
    import database, settings, monitor_fleet
    from core import ServerMonitor
    db=Mock()
    monkeypatch.setattr(settings,'SUPER_ADMIN_ID',999)
    monkeypatch.setattr(database,'Database',lambda:db)
    claim=Mock(side_effect=psycopg2.OperationalError('synthetic checkout failure'))
    install=Mock()
    monkeypatch.setattr(monitor_fleet,'claim_install',claim)
    monkeypatch.setattr(ServerMonitor,'install_agent_service',install)
    asyncio.run(monitor_fleet.fleet_install_job(None))
    claim.assert_called_once_with(db,999)
    install.assert_not_called()
    db.execute.assert_not_called()


def test_agent_transport_database_failure_is_structured_local_failure(monkeypatch):
    from unittest.mock import Mock,AsyncMock
    import psycopg2
    import database,core
    db=Mock()
    db.get_agent_transport.side_effect=psycopg2.OperationalError('synthetic connection failure')
    monkeypatch.setattr(database,'Database',lambda:db)
    send=AsyncMock()
    monkeypatch.setattr(core.GLOBAL_WS_POOL,'request',send)
    result=asyncio.run(core.ServerMonitor.ws_send_command('192.0.2.1',12345,None,{'action':'get_stats'}))
    assert result['error_code']=='AGENT_TRANSPORT_LOOKUP_UNAVAILABLE'
    assert 'synthetic' not in result['error']
    send.assert_not_awaited()
