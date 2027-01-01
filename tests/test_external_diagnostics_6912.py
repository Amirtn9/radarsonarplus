"""Offline regression fixtures modeled on official provider response schemas."""
import ast
import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import unittest
from unittest.mock import patch, AsyncMock, Mock
from types import SimpleNamespace

import ip_reputation as rep
import network_diagnostics as diag
from report_delivery import chunks, fresh_status

ROOT=Path(__file__).resolve().parents[1]
IP='8.8.8.8'


class Reputation(unittest.TestCase):
    def setUp(self):
        rep._CACHE.clear()
        self.env=patch.dict(os.environ,{'SONAR_PROXYCHECK_API_KEY':'','SONAR_IPQS_API_KEY':'','SONAR_ABUSEIPDB_API_KEY':'','SONAR_IPINFO_TOKEN':'','SONAR_IPLOCATION_API_KEY':''})
        self.env.start()
        self.addCleanup(self.env.stop)
        for name,provider in [('_ripestat','RIPEstat'),('_tor_project','Tor Project')]:
            p=patch.object(rep,name,return_value=rep._empty(provider,'unavailable'))
            p.start();self.addCleanup(p.stop)

    def test_proxycheck_99_operator_and_cache(self):
        response={'status':'ok',IP:{
            'network':{'type':'Hosting','asn':'AS1234','provider':'fixture network'},
            'location':{'country_code':'DE','city_name':'Berlin'},
            'detections':{'risk':99,'confidence':95,'vpn':True,'tor':False,'proxy':True,'hosting':True},
            'operator':{'name':'Psiphon'}}}
        with patch.object(rep,'_request',return_value=(response,'ok')) as req:
            result=rep.lookup_ip(IP)
            self.assertEqual(rep.lookup_ip(IP),result)
        self.assertEqual(req.call_count,1)
        self.assertEqual(req.call_args.args[0],'https://proxycheck.io/v3/'+IP)
        self.assertEqual(req.call_args.args[1],{'tag':'0'})
        out=result['providers'][0]
        self.assertEqual(out['risk_score'],99)
        self.assertIs(out['detections']['tor'],False)
        self.assertIsNone(out['detections']['compromised'])
        self.assertIn('99 / 100',rep.format_reputation(result))
        self.assertIn('Psiphon',rep.format_reputation(result))

    def test_ipqs_separate_score(self):
        p={'status':'ok',IP:{'detections':{'risk':8},'network':{'type':'Residential'}}}
        q={'success':True,'fraud_score':99,'vpn':True,'active_vpn':True,'tor':False,'connection_type':'Corporate'}
        with patch.dict(os.environ,{'SONAR_IPQS_API_KEY':'example-fixture'}),patch.object(rep,'_request',side_effect=lambda url,params,**kw:(p,'ok') if 'proxycheck.io' in url else (q,'ok')):
            result=rep.lookup_ip(IP)
        self.assertEqual(result['providers'][0]['risk_score'],8)
        self.assertIsNone(result['providers'][0]['fraud_score'])
        self.assertEqual(result['providers'][1]['fraud_score'],99)
        self.assertIsNone(result['providers'][1]['risk_score'])
        self.assertNotIn('example-fixture',str(result))

    def test_bad_values_and_quota_are_unknown(self):
        with patch.object(rep,'_request',return_value=({'status':'ok',IP:{'detections':{'risk':-1,'vpn':'false'}}},'ok')):
            row=rep.lookup_ip(IP)['providers'][0]
        self.assertEqual(row['status'],'partial')
        self.assertIsNone(row['risk_score'])
        self.assertIsNone(row['detections']['vpn'])
        rep._CACHE.clear()
        with patch.object(rep,'_request',return_value=(None,'quota')):
            report=rep.lookup_ip(IP)
        self.assertEqual(report['status'],'unknown')
        self.assertIsNone(report['providers'][0]['risk_score'])
        self.assertNotIn('0 / 100',rep.format_reputation(report))

    def test_private_and_invalid_targets_never_sent(self):
        with patch.object(rep,'_request') as req:
            for ip in ['127.0.0.1','10.0.0.1','192.0.2.1','224.1.1.1','::1','::ffff:8.8.8.8','https://8.8.8.8','8.8.8.8?x=1']:
                self.assertEqual(rep.lookup_ip(ip)['status'],'unsupported_target',ip)
            req.assert_not_called()

    def test_https_quota_no_redirects(self):
        response=Mock(status_code=429)
        response.__enter__=Mock(return_value=response)
        response.__exit__=Mock(return_value=False)
        with patch.object(rep.requests,'get',return_value=response) as get:
            self.assertEqual(rep._request('https://proxycheck.io/v3/'+IP,{}),(None,'quota'))
        self.assertFalse(get.call_args.kwargs['allow_redirects'])


class Ping(unittest.TestCase):
    def test_actual_nested_schema_and_metadata(self):
        nodes={'ir1.example':['ir','Iran','Shiraz','1.2.3.4','AS123'],
               'us1.example':['us','USA','New York'],'xx1.example':['ch','Switzerland','Bern']}
        result={'ir1.example':[[['OK',.044,IP],['TIMEOUT',3],['OK',.046,IP]]],
                'us1.example':[[['TIMEOUT',3]]],
                'xx1.example':[[None]]}
        with patch.object(diag,'_get',side_effect=[{'request_id':'fixture-123','nodes':nodes},result]):
            ok,data=diag.query_ping(IP)
        self.assertTrue(ok)
        self.assertTrue(data['complete'])
        self.assertEqual(data['nodes'][0]['avg_ms'],45)
        self.assertEqual(data['nodes'][1]['state'],'timeout')
        self.assertEqual(data['nodes'][2]['state'],'unavailable')
        self.assertIn('Shiraz',diag.format_ping(data,iran_only=True))
        self.assertNotIn('New York',diag.format_ping(data,iran_only=True))

    def test_pending_and_malformed_distinct(self):
        self.assertEqual(diag.node_result('node',[],None)['state'],'pending')
        self.assertEqual(diag.node_result('node',[],[[['MALFORMED',.1]]])['state'],'unavailable')
        self.assertEqual(diag.node_result('node',[],[[['OK',-1]]])['state'],'unavailable')

    def test_reject_private_injected_id(self):
        with patch.object(diag,'_get') as get:
            self.assertFalse(diag.query_ping('10.0.0.1')[0])
            self.assertFalse(diag.query_ping('example.com?host=hidden')[0])
            get.assert_not_called()
        with patch.object(diag,'_get',return_value={'request_id':'../abc','nodes':{'x':[]}}) as get:
            self.assertFalse(diag.query_ping(IP)[0])
            self.assertEqual(get.call_count,1)

    def test_independent_agent_diagnostic(self):
        with patch.object(diag,'query_ping',return_value=(True,{'nodes':[{'state':'reachable'}]})):
            self.assertEqual(diag.checkhost_ping(IP),'ping_reachable')
        with patch.object(diag,'query_ping',return_value=(True,{'nodes':[{'state':'pending'}]})):
            self.assertEqual(diag.checkhost_ping(IP),'unknown')

    def test_partial_report_keeps_pending(self):
        with patch.object(diag,'_get',side_effect=[{'request_id':'r','nodes':{'a':['ir','Iran','Tehran'],'b':['de','Germany','Berlin']}},{'a':[[['OK',.05,IP]]],'b':None}]),patch.object(diag.time,'monotonic',side_effect=[0,0,0,100,100]):
            ok,data=diag.query_ping(IP)
        self.assertTrue(ok)
        self.assertFalse(data['complete'])
        self.assertEqual(data['nodes'][1]['state'],'pending')


class Delivery(unittest.TestCase):
    def test_freshness(self):
        now=datetime.now(timezone.utc)
        self.assertEqual(fresh_status({'last_status':'Online','last_checked_at':now},now),'Online')
        self.assertEqual(fresh_status({'last_status':'Offline','last_checked_at':now-timedelta(minutes=6)},now),'Unknown')
        self.assertEqual(fresh_status({'last_status':'Unknown','last_checked_at':now},now),'Unknown')
        self.assertEqual(fresh_status({'last_status':'Offline'},now),'Unknown')

    def test_utf16_chunks(self):
        text=('🟢 سرور من\n'*900)+'a'*5000
        pages=list(chunks(text))
        self.assertEqual(''.join(pages),text)
        self.assertTrue(all(len(p.encode('utf-16-le'))//2<=3800 for p in pages))


class ReportJob(unittest.IsolatedAsyncioTestCase):
    async def test_report_failure_does_not_advance_timestamp(self):
        import datetime as dt
        node=next(n for n in ast.parse((ROOT/'cronjobs.py').read_text()).body if isinstance(n,ast.AsyncFunctionDef) and n.name=='_send_server_report')
        now=datetime.now(timezone.utc)
        db=SimpleNamespace(check_access=lambda *args:(True,None),get_all_user_servers=lambda uid:[
            {'name':'Fresh 🟢','is_active':True,'last_status':'Online','last_agent_status':'Online','last_cpu':10,'last_ram':30,'last_checked_at':now},
            {'name':'Stale','is_active':True,'last_status':'Offline','last_agent_status':'Online','last_cpu':99,'last_ram':99,'last_checked_at':now-timedelta(hours=1)}],
            set_setting=Mock())
        async def run_sync(fn,*args):return fn(*args)
        send=AsyncMock(side_effect=[False,True])
        scope=dict(dt=dt,db=db,run_sync=run_sync,SUPER_ADMIN_ID=1,send_notification=send,
                   _datetime_setting=lambda *args:datetime.min,get_tehran_datetime=lambda:now,
                   get_jalali_str=lambda:'test',logger=logging.getLogger('report-test'))
        exec(compile(ast.Module(body=[node],type_ignores=[]),'cronjobs.py','exec'),scope)
        await scope['_send_server_report'](None,42,{'report_interval':'10'},now.replace(tzinfo=None))
        db.set_setting.assert_not_called()
        report=send.call_args.args[2]
        self.assertIn('متصل: 1',report)
        self.assertIn('قطع: 0',report)
        self.assertIn('نامشخص: 1',report)
        self.assertNotIn('99.0%',report)
        await scope['_send_server_report'](None,42,{'report_interval':'10'},now.replace(tzinfo=None))
        db.set_setting.assert_called_once()

    async def test_private_fallback_sends_all_pages(self):
        node=next(n for n in ast.parse((ROOT/'notifications.py').read_text()).body if isinstance(n,ast.AsyncFunctionDef) and n.name=='send_notification')
        import uuid
        async def run_sync(fn,*args):return fn(*args)
        messages=[]
        async def send_limited(bot,**kwargs):
            if kwargs['chat_id']==-100:
                raise RuntimeError('fixture channel unavailable')
            messages.append(kwargs['text'])
        db=SimpleNamespace(get_user_channels=lambda owner:[{'chat_id':-100,'categories':['report']}])
        scope=dict(uuid=uuid,run_sync=run_sync,send_limited=send_limited,log=logging.getLogger('report-test'))
        exec(compile(ast.Module(body=[node],type_ignores=[]),'notifications.py','exec'),scope)
        report='🟢 گزارش سرور\n'*900
        ok=await scope['send_notification'](SimpleNamespace(bot=None),42,report,'report',db=db)
        self.assertTrue(ok)
        self.assertGreater(len(messages),1)
        self.assertEqual(''.join(messages),report)


class WebOwnership(unittest.TestCase):
    def test_cross_tenant_rejected_before_provider(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from console_api import make_router
        store=SimpleNamespace(workspace=lambda uid:uid,db=SimpleNamespace(execute=lambda sql,args,fetch: {'ip':IP} if args==(7,42) else None))
        async def guarded(fn):return fn()
        app=FastAPI()
        app.include_router(make_router(store,lambda:42,guarded))
        with TestClient(app) as client,patch.object(rep,'lookup_ip',return_value={'status':'unsupported_target','ip':None,'providers':[]}) as lookup:
            self.assertEqual(client.post('/api/console/servers/8/ip-reputation').status_code,404)
            lookup.assert_not_called()
            self.assertEqual(client.post('/api/console/servers/7/ip-reputation').status_code,200)
            lookup.assert_called_once_with(IP)
        with TestClient(app) as client,patch.object(diag,'query_ping') as ping:
            self.assertEqual(client.post('/api/console/servers/8/network-check').status_code,404)
            ping.assert_not_called()


if __name__=='__main__':
    unittest.main()


def test_parsabr_only_receives_single_origin_and_never_changes_risk(monkeypatch):
    from collections import OrderedDict
    monkeypatch.setattr(rep,'_CACHE',OrderedDict())
    monkeypatch.setattr(rep,'_PARSABR_WINDOW',[])
    monkeypatch.setattr(rep,'_PARSABR_BACKOFF',0)
    ripe=rep._empty('RIPEstat','ok')
    ripe['network']={'asn':'AS12345','range':'192.0.2.0/24'}
    monkeypatch.setattr(rep,'lookup_ip',lambda target:dict(ip=target,status='ok',providers=[ripe]))
    raw={'graph':{'nodes':[dict(id='AS12345',asn=12345,focus=True,name='Fixture')],
                  'edges':[{'from':'AS12346','to':'AS12345'},{'from':'AS12345','to':'AS12347'}]},
         'data_timestamp':'2025-01-01T00:00:00Z'}
    with patch.object(rep,'_request',return_value=(raw,'ok')) as req:
        r=rep.lookup_routed_ip('192.0.2.1')
        assert r['parsabr']['incoming']==['AS12346']
        assert 'پارس‌ابر' in rep.format_reputation(r)
        assert rep.analyse(r)['coverage']['scored']==0
        rep.lookup_routed_ip('192.0.2.2')
        for invalid in ['AS12345, AS12346','AS64512','AS1?test','AS4294967296']:
            ripe['network']['asn']=invalid
            assert 'parsabr' not in rep.lookup_routed_ip('192.0.2.1')
        req.assert_called_once_with('https://bgp.parsabr.com/api/v1/asns/12345',{})
        assert rep._parsabr('AS12346')['status']=='invalid_response'
        req.return_value=(None,'quota')
        assert rep._parsabr('AS12347')['status']=='quota'
        assert rep._parsabr('AS12348')['status']=='quota'
        assert req.call_count==3


def test_icmp_unanswered_ratio_excludes_unknown_results():
    def node(*values):
        return diag.node_result('fixture',[],[list(values)])
    row=node(['OK',.02],['OK',.04],['TIMEOUT',1])
    assert row['icmp_loss_pct']==33.3
    assert '33.3%' in diag.format_ping({'nodes':[row],'complete':True})
    assert node(['TIMEOUT',1])['icmp_loss_pct']==100
    assert node(['OK',.01],['ERROR'])['icmp_loss_pct'] is None
    assert node()['icmp_loss_pct'] is None


def test_prefix_origin_validation_and_visibility_are_independent(monkeypatch):
    key=('2001:db8::/32','AS12345')
    validation={'prefix':key[0],'resource':12345,'status':'invalid_length'}
    visibility={'resource':key[0],'visibility':{'v6':{'total_ris_peers':8,'ris_peers_seeing':6}}}
    def request(url,params):
        if 'rpki-validation' in url:
            assert params=={'resource':'12345','prefix':key[0]}
            return {'status':'ok','data':validation},'ok'
        assert params=={'resource':key[0]}
        return {'status':'ok','data':visibility},'ok'
    monkeypatch.setattr(rep,'_request',request)
    result=rep._prefix_info(key)
    assert result['rpki']=='invalid_length' and result['percent']==75
    validation['resource']=23456
    assert 'rpki' not in rep._prefix_info(key)
    validation['resource']=12345
    validation['prefix']='2001:db8::/48'
    visibility['visibility']['v6']['total_ris_peers']=0
    assert rep._prefix_info(key)['status']=='unavailable'
    visibility['visibility']['v6']['total_ris_peers']=5
    assert 'percent' not in rep._prefix_info(key)


def test_ambiguous_origin_cannot_trigger_followup_requests(monkeypatch):
    data={'prefix':'192.0.2.0/24'}
    monkeypatch.setattr(rep,'_request',lambda *args:({'status':'ok','data':data},'ok'))
    monkeypatch.setattr(rep,'lookup_ip',lambda ip:{'providers':[rep._ripestat(ip)]})
    def forbidden(*args):
        raise AssertionError('ambiguous origin must not trigger another lookup')
    monkeypatch.setattr(rep,'_cached',forbidden)
    for origins in ([12345]*12+[12346],[12345,None],[12345,'²'],[12345,12346]):
        data['asns']=origins
        assert 'parsabr' not in rep.lookup_routed_ip('192.0.2.1')


def test_packet_summary_keeps_real_denominator_and_orders_iran_first():
    rows=[diag.node_result('x',['DE','Germany','West'],[[['TIMEOUT']]*4]),
          diag.node_result('y',['IR','Iran','East'],[[['OK',.012],['TIMEOUT'],['TIMEOUT'],['TIMEOUT']]]),
          diag.node_result('z',['IR','Iran','North'],[[['OK',.01]]*4])]
    lines=diag.packet_lines(rows)
    assert '1/4' in lines[0] and '12 / 12 / 12 ms' in lines[0]
    assert '4/4' in lines[1] and '0/4' in lines[2]
