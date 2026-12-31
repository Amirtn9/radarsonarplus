"""Offline IPLocation.net v2 response and transport regression tests."""
import json
import os
import unittest
from unittest.mock import Mock, patch

import ip_reputation as rep

IP = '45.55.85.114'
KEY = 'fixture-secret'
ENV = {'SONAR_IPLOCATION_API_KEY': KEY}


def fixture():
    return {'ip':IP,'response_code':'200','result':'1','provider':'Example VPN',
            'fraud_score':'91','proxy_type':'VPN','is_proxy':True,'is_vpn':True,'is_tor':False,
            'proxy_details':{'provider':'Example VPN','fraud_score':'91','proxy_type':'VPN',
                             'is_proxy':True,'is_vpn':True,'is_tor':False,'last_seen_days':'0',
                             'threat':'','port':12345}}


class IPLocation(unittest.TestCase):
    def setUp(self):
        rep._CACHE.clear()
        self.addCleanup(rep._CACHE.clear)

    def test_official_post_and_report(self):
        response = Mock(status_code=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = [json.dumps(fixture()).encode()]
        with patch.dict(os.environ, ENV),patch.object(rep.requests,'post',return_value=response) as post:
            r = rep._iplocation(IP)
        self.assertEqual(post.call_args.args[0],'https://api.iplocation.net/v2/proxy-check')
        kw = post.call_args.kwargs
        self.assertEqual(kw['json'],{'ip':IP})
        self.assertEqual(kw['params'],{})
        self.assertEqual(kw['headers']['Authorization'],'Bearer '+KEY)
        self.assertFalse(kw['allow_redirects'])
        self.assertEqual(r['status'],'ok')
        self.assertEqual(r['fraud_score'],91)
        self.assertEqual(r['operator'],'Example VPN')
        self.assertIs(r['detections']['vpn'],True)
        self.assertIs(r['detections']['tor'],False)
        self.assertEqual(r['evidence']['last_seen_days'],0)
        self.assertNotIn(KEY,str(r))
        self.assertNotIn('port',r['evidence'])
        proxy = rep._empty('ProxyCheck.io','ok')
        proxy.update(risk_score=33,detections={'vpn':False,'hosting':True})
        report = {'ip':IP,'status':'ok','providers':[proxy,r]}
        a = rep.analyse(report)
        self.assertEqual(a['peak']['provider'],'IPLocation.net')
        self.assertEqual(a['coverage']['scored'],2)
        self.assertEqual(next(s for s in a['signals'] if s['key']=='vpn')['state'],'conflict')
        text = rep.format_reputation(report)
        self.assertIn('91 / 100',text)
        self.assertIn('Example VPN',text)
        self.assertIn('نوع اتصال گزارش‌شده: VPN',text)
        self.assertIn('رده محلی رادار',text)

    def test_nested_conflicts_missing_fields_and_proxy_list(self):
        raw = {'ip':IP,'response_code':200,'result':'0',
               'fraud_score':'91','proxy_details':{'fraud_score':'80','is_vpn':True},
               'is_vpn':False}
        with patch.dict(os.environ,ENV),patch.object(rep,'_request',return_value=(raw,'ok')):
            r=rep._iplocation(IP)
        self.assertEqual(r['status'],'partial')
        self.assertIsNone(r['fraud_score'])
        self.assertIsNone(r['detections']['vpn'])
        self.assertIsNone(r['detections']['proxy'])
        self.assertIsNone(r['operator'])

    def test_string_zero_and_nested_only(self):
        raw={'ip':IP,'response_code':'200','proxy_details':{'fraud_score':'0','is_proxy':False}}
        with patch.dict(os.environ,ENV),patch.object(rep,'_request',return_value=(raw,'ok')):
            r=rep._iplocation(IP)
        self.assertEqual(r['fraud_score'],0)
        self.assertIs(r['detections']['proxy'],False)
        self.assertIsNone(r['detections']['vpn'])

    def test_no_key_wrong_ip_bad_score_and_quota(self):
        with patch.dict(os.environ,{'SONAR_IPLOCATION_API_KEY':''}),patch.object(rep,'_request') as req:
            self.assertEqual(rep._iplocation(IP)['status'],'not_configured')
            req.assert_not_called()
        for raw,status,expected in [(None,'quota','quota'),({'response_code':'429'},'ok','quota'),
                                    ({**fixture(),'ip':'1.1.1.1'},'ok','invalid_response'),
                                    ({'ip':IP,'response_code':'200','fraud_score':'101'},'ok','partial')]:
            with patch.dict(os.environ,ENV),patch.object(rep,'_request',return_value=(raw,status)):
                r=rep._iplocation(IP)
            self.assertEqual(r['status'],expected)
            self.assertIsNone(r['fraud_score'])

    def test_provider_registered_cache_and_explicit_only(self):
        with patch.dict(os.environ,{'SONAR_IPLOCATION_API_KEY':KEY,'SONAR_IPQS_API_KEY':'',
                                     'SONAR_ABUSEIPDB_API_KEY':'','SONAR_IPINFO_TOKEN':''}), \
             patch.object(rep,'_iplocation',return_value=rep._empty('IPLocation.net','ok')) as loc, \
             patch.object(rep,'_proxycheck',return_value=rep._empty('ProxyCheck.io','ok')), \
             patch.object(rep,'_ripestat',return_value=rep._empty('RIPEstat','ok')), \
             patch.object(rep,'_tor_project',return_value=rep._empty('Tor Project','ok')):
            report=rep.lookup_ip(IP)
            self.assertEqual(report['analysis']['coverage']['total'],7)
            self.assertIn('IPLocation.net',[r['provider'] for r in report['providers']])
            rep.lookup_ip(IP)
            rep.lookup_ip(IP,include_ipqs=False)
            rep.lookup_ip('127.0.0.1')
            loc.assert_called_once_with(IP,key=KEY)


if __name__=='__main__':
    unittest.main()
