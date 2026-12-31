"""Multi-source reputation: official response schemas, deterministic evidence, no network."""
import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, Mock
import ip_reputation as rep

IP='8.8.8.8'
NOW=datetime.now(timezone.utc)
KEYS={'SONAR_IPQS_API_KEY':'fixture','SONAR_ABUSEIPDB_API_KEY':'fixture',
      'SONAR_IPINFO_TOKEN':'fixture','SONAR_PROXYCHECK_API_KEY':'','SONAR_IPLOCATION_API_KEY':''}


class Intelligence(unittest.TestCase):
    def setUp(self):
        rep._CACHE.clear();rep._TOR_CACHE=None
        self.addCleanup(rep._CACHE.clear)
        self.addCleanup(setattr,rep,'_TOR_CACHE',None)

    def test_hosting_baseline_not_fraud(self):
        row=rep._empty('ProxyCheck.io','ok')
        row.update(risk_score=33,confidence=100,detections={'hosting':True,'vpn':False,'tor':False,'proxy':False},
                   network={'type':'Hosting','provider':'Fixture hosting'})
        report={'ip':IP,'status':'ok','providers':[row,rep._empty('IPQualityScore','not_configured')]}
        a=rep.analyse(report)
        self.assertEqual(a['level'],'medium')
        self.assertEqual(a['peak']['value'],33)
        self.assertEqual(a['coverage']['scored'],1)
        self.assertTrue(any('امتیاز پایه Hosting' in x for x in a['insights']))
        text=rep.format_reputation(report)
        self.assertIn('33 / 100',text)
        self.assertIn('کلید تنظیم نشده',text)
        self.assertNotIn('33%',text)

    def test_parallel_provider_results_conflicts_and_independent_scores(self):
        def request(url,params,**kwargs):
            if 'proxycheck.io' in url:
                return {'status':'ok',IP:{'network':{'type':'Hosting','provider':'Fixture'},
                    'detections':{'risk':33,'hosting':True,'vpn':False,'tor':False,'proxy':False}}},'ok'
            if 'ipqualityscore.com' in url:
                return {'success':True,'fraud_score':99,'vpn':True,'proxy':True,'recent_abuse':True},'ok'
            if 'abuseipdb.com' in url:
                self.assertEqual(params,{'ipAddress':IP,'maxAgeInDays':90})
                self.assertEqual(kwargs['headers']['Key'],'fixture')
                return {'data':{'ipAddress':IP,'isPublic':True,'abuseConfidenceScore':15,'totalReports':2,
                              'numDistinctUsers':2,'lastReportedAt':'2026-01-01T01:02:03+00:00','isTor':False}},'ok'
            if 'api.ipinfo.io' in url:
                return {'ip':IP,'as':{'asn':'AS15169','name':'Fixture','type':'hosting'},
                        'geo':{'country_code':'US'},'anonymous':{'is_vpn':True,'is_proxy':False,'name':'Fixture VPN'},
                        'is_hosting':True,'is_anonymous':True},'ok'
            if 'stat.ripe.net' in url:
                return {'status':'ok','data':{'asns':['15169'],'prefix':'8.8.8.0/24'}},'ok'
            raise AssertionError(url)
        stamp=NOW.strftime('%Y-%m-%d %H:%M:%S')
        with patch.dict(os.environ,KEYS),patch.object(rep,'_request',side_effect=request) as req,patch.object(rep,'_request_bytes',return_value=(f'ExitAddress {IP} {stamp}\n'.encode(),'ok')) as tor:
            r=rep.lookup_ip(IP);a=r['analysis']
            self.assertEqual(a['coverage'],{'received':6,'total':7,'reputation':4,'scored':3,'configured':6})
            self.assertEqual({x['provider']:x['value'] for x in a['scores']},{'ProxyCheck.io':33,'IPQualityScore':99,'AbuseIPDB':15})
            self.assertEqual(a['peak']['provider'],'IPQualityScore')
            vpn=next(x for x in a['signals'] if x['key']=='vpn')
            self.assertEqual(vpn['state'],'conflict')
            self.assertEqual(vpn['positive'],['IPQualityScore','IPinfo'])
            self.assertEqual(vpn['negative'],['ProxyCheck.io'])
            self.assertTrue(next(x for x in a['signals'] if x['key']=='tor_exit')['positive'])
            self.assertEqual(a['operators'],[{'provider':'IPinfo','name':'Fixture VPN'}])
            self.assertEqual(req.call_count,5)
            self.assertEqual(tor.call_count,1)
            # A second Tor lookup downloads no new feed and never sends the target.
            result=rep._tor_project('1.1.1.1')
            self.assertIs(result['detections']['tor_exit'],False)
            self.assertEqual(tor.call_count,1)
            self.assertEqual(tor.call_args.args[1],{})
            self.assertNotIn('fixture',str(r))
            self.assertIn('99 / 100',rep.format_reputation(r))
            self.assertIn('اختلاف',rep.format_reputation(r))

    def test_no_keys_and_failures_never_convert_to_clean(self):
        keys={k:'' for k in KEYS}
        with patch.dict(os.environ,keys),patch.object(rep,'_request',return_value=(None,'quota')) as req,patch.object(rep,'_request_bytes',return_value=(None,'unavailable')):
            report=rep.lookup_ip(IP)
            self.assertEqual(req.call_count,2)
            self.assertEqual(report['analysis']['level'],'unknown')
            self.assertEqual(report['analysis']['coverage']['received'],0)
            self.assertEqual(report['analysis']['coverage']['configured'],3)
            self.assertEqual(report['analysis']['scores'],[])
            self.assertNotIn('0 / 100',rep.format_reputation(report))

    def test_ipinfo_basic_and_invalid_target(self):
        with patch.dict(os.environ,KEYS),patch.object(rep,'_request',return_value=({'ip':IP,'is_anonymous':False,'is_hosting':True},'ok')):
            r=rep._ipinfo(IP)
            self.assertIs(r['detections']['hosting'],True)
            self.assertIsNone(r['detections']['vpn'])
        with patch.dict(os.environ,KEYS),patch.object(rep,'_request',return_value=({'ip':'1.1.1.1','is_anonymous':False},'ok')):
            self.assertEqual(rep._ipinfo(IP)['status'],'invalid_response')

    def test_abuse_wrong_address_no_data_and_no_credentials(self):
        with patch.dict(os.environ,KEYS),patch.object(rep,'_request',return_value=({'data':{'ipAddress':'1.1.1.1','isPublic':True,'abuseConfidenceScore':100}},'ok')):
            r=rep._abuseipdb(IP)
            self.assertEqual(r['status'],'invalid_response')
            self.assertIsNone(r['abuse_score'])

    def test_stale_tor_feed_unknown(self):
        stamp=(NOW-timedelta(days=10)).strftime('%Y-%m-%d %H:%M:%S')
        with patch.object(rep,'_request_bytes',return_value=(f'ExitAddress {IP} {stamp}\n'.encode(),'ok')):
            self.assertEqual(rep._tor_project(IP)['status'],'invalid_response')
            self.assertIsNone(rep._tor_project(IP)['detections'].get('tor_exit'))

    def test_datacenter_compatibility_uses_single_source(self):
        with patch.object(rep,'_request',return_value=({'status':'ok',IP:{'network':{'provider':'Fixture'},'detections':{'risk':33}}},'ok')) as req,patch.object(rep,'_request_bytes') as tor:
            r=rep.lookup_ip(IP,include_ipqs=False)
            self.assertEqual(len(r['providers']),1)
            req.assert_called_once();tor.assert_not_called()

    def test_ripestat_prefix_must_match_target(self):
        with patch.object(rep,'_request',return_value=({'status':'ok','data':{'asns':['123'],'prefix':'1.1.1.0/24'}},'ok')):
            row=rep._ripestat(IP)
            self.assertEqual(row['status'],'partial')
            self.assertEqual(row['network'],{})

    def test_control_characters_removed_and_missing_flags_unknown(self):
        self.assertEqual(rep._safe('Fixture\u202e VPN\x00'),'Fixture VPN')
        report={'ip':IP,'status':'ok','providers':[rep._empty('RIPEstat','ok')]}
        self.assertEqual(rep.analyse(report)['level'],'unknown')
        self.assertTrue(all(s['state']=='unknown' for s in rep.analyse(report)['signals']))
