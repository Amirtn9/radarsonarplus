"""Synthetic profiles only; real core tests never dial customer endpoints."""
import base64
import copy
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlencode

import pytest

import monitor_agent as agent

UUID='00000000-0000-4000-8000-000000000001'


def vless(**values):
    return 'vless://'+UUID+'@192.0.2.1:443?'+urlencode(values)


def test_sni_defaults_to_ws_host_without_changing_dial_address():
    outbound=agent.parse_xray_config(vless(type='ws',security='tls',host='cdn.example.org',path='/socket'))
    assert outbound['settings']['vnext'][0]['address']=='192.0.2.1'
    assert outbound['streamSettings']['tlsSettings']['serverName']=='cdn.example.org'
    assert outbound['streamSettings']['tlsSettings']['allowInsecure'] is False
    explicit=agent.parse_xray_config(vless(type='ws',security='tls',host='cdn.example.org',sni='tls.example.org'))
    assert explicit['streamSettings']['tlsSettings']['serverName']=='tls.example.org'


@pytest.mark.parametrize('tls,expected', [('', 'none'), ('none','none'), (False,'none'),('false','none'),('tls','tls'),(True,'tls')])
def test_vmess_tls_flags(tls,expected):
    values={'add':'example.org','port':443,'id':UUID,'net':'ws','tls':tls,'host':'cdn.example.org'}
    link='vmess://'+base64.b64encode(json.dumps(values).encode()).decode()
    assert agent.parse_xray_config(link)['streamSettings']['security']==expected


def test_grpc_and_trojan_xhttp_transport_options_are_preserved():
    result=agent.parse_xray_config(vless(type='grpc',security='tls',serviceName='my-service',mode='multi'))
    assert result['streamSettings']['grpcSettings']=={'serviceName':'my-service','multiMode':True}
    uri='trojan://synthetic-password@example.org:443?'+urlencode(dict(type='xhttp',security='tls',path='/up',mode='stream-one',extra='{"noGRPCHeader":true}'))
    result=agent.parse_xray_config(uri)
    assert result['streamSettings']['network']=='xhttp'
    assert result['streamSettings']['xhttpSettings']['extra']=={'noGRPCHeader':True}


def test_full_json_subscription_and_probe_keep_routing_dns_and_chain():
    profile={'remarks':'routed profile','inbounds':[{'tag':'desktop-socks','listen':'0.0.0.0','port':1080}],
             'outbounds':[{'protocol':'blackhole','tag':'blocked'},
                          agent.parse_xray_config(vless(type='ws',security='tls',host='example.org'))],
             'routing':{'rules':[{'type':'field','inboundTag':['desktop-socks'],'outboundTag':'proxy'}]},
             'dns':{'servers':['localhost']},'api':{'tag':'api','services':['HandlerService']}}
    original=copy.deepcopy(profile)
    items=agent.parse_subscription_links(json.dumps(profile))
    assert len(items)==1
    parsed=agent.parse_xray_config(items[0]['link'])
    config=agent.build_probe_config(parsed,18081)
    for field in ('routing','dns','outbounds'):assert config[field]==profile[field]
    assert config['inbounds'][0]['tag']=='desktop-socks'
    assert config['inbounds'][0]['listen']=='127.0.0.1'
    assert config['inbounds'][0]['port']==18081
    assert 'api' not in config
    assert profile==original


def test_share_probe_cannot_accidentally_bypass_proxy_through_geoip_rules():
    config=agent.build_probe_config(agent.parse_xray_config(vless(type='ws',security='none')),18081)
    assert 'routing' not in config
    assert len(config['outbounds'])==1
    assert config['outbounds'][0]['protocol']=='vless'


def test_plaintext_is_explicitly_scoped_to_compatibility_core():
    assert agent.needs_compatibility_core(agent.parse_xray_config(vless(type='ws',security='none')))
    assert not agent.needs_compatibility_core(agent.parse_xray_config(vless(type='ws',security='tls')))
    encrypted=agent.parse_xray_config(vless(type='ws',security='none',encryption='mlkem768x25519plus.native.0rtt.synthetic'))
    assert not agent.needs_compatibility_core(encrypted)
    localhost=agent.parse_xray_config(vless(type='ws',security='none').replace('192.0.2.1','127.0.0.1'))
    assert not agent.needs_compatibility_core(localhost)


def test_latest_core_flattens_single_server_outbounds_without_mutating_input():
    profiles=[
        {'protocol':'vless','settings':{'vnext':[{'address':'vless.example','port':443,
            'users':[{'id':UUID,'encryption':'none','flow':'xtls-rprx-vision'}]}]}},
        {'protocol':'vmess','settings':{'vnext':[{'address':'vmess.example','port':443,
            'users':[{'id':UUID,'alterId':0,'security':'auto'}]}]}},
        {'protocol':'trojan','settings':{'servers':[{'address':'trojan.example','port':443,
            'password':'synthetic-password'}]}},
        {'protocol':'shadowsocks','settings':{'servers':[{'address':'ss.example','port':8388,
            'method':'aes-128-gcm','password':'synthetic-password'}]}},
    ]
    originals=copy.deepcopy(profiles)

    for profile in profiles:
        agent._normalize_latest_outbounds(profile)
        assert 'vnext' not in profile['settings']
        assert 'servers' not in profile['settings']
        assert profile['settings']['address'].endswith('.example')
        assert profile['settings']['port'] in (443,8388)
    assert profiles[0]['settings']['id']==UUID
    assert profiles[0]['settings']['flow']=='xtls-rprx-vision'
    assert profiles[1]['settings']['security']=='auto'
    assert profiles[2]['settings']['password']=='synthetic-password'
    assert profiles[3]['settings']['method']=='aes-128-gcm'
    assert originals[0]['settings']['vnext'][0]['users'][0]['id']==UUID


def test_latest_core_rejects_lossy_multi_endpoint_outbound_conversion():
    profile={'protocol':'vless','settings':{'vnext':[
        {'address':'one.example','port':443,'users':[{'id':UUID,'encryption':'none'}]},
        {'address':'two.example','port':443,'users':[{'id':UUID,'encryption':'none'}]}]}}
    with pytest.raises(ValueError,match='XRAY_CONFIG_UNSUPPORTED'):
        agent._normalize_latest_outbounds(profile)


@pytest.mark.parametrize('exitcode,http_code', [(0,'403'),(0,'500'),(28,'000'),(6,'000'),(60,'000'),(97,'000')])
def test_target_failures_do_not_claim_config_is_broken(tmp_path,monkeypatch,exitcode,http_code):
    (tmp_path/'xray').touch();(tmp_path/'geoip.dat').touch()
    monkeypatch.setattr(agent,'WORK_DIR',str(tmp_path))
    monkeypatch.setattr(agent,'XRAY_BIN',str(tmp_path/'xray'))
    monkeypatch.setattr(agent,'check_port_open',lambda *a:True)
    monkeypatch.setattr(agent,'_lowprio_prefix',lambda:[])
    class Process:
        def poll(self):return None
        def kill(self):pass
        def wait(self,**kwargs):pass
    monkeypatch.setattr(agent.subprocess,'Popen',lambda *a,**k:Process())
    monkeypatch.setattr(agent.subprocess,'run',lambda cmd,**kw:subprocess.CompletedProcess(cmd,exitcode,stdout=http_code+' 0.1',stderr=''))
    result=agent.test_config_logic(agent.parse_xray_config(vless(type='ws',security='tls')),0)
    assert result['status']=='Unknown'
    assert result['error_code']
    assert len(result['probes'])==6  # one bounded retry per independent target
    assert not agent._TEST_PORTS
    assert not list(tmp_path.glob('config_*.json'))


def test_unknown_installed_runtime_is_not_reported_as_expected_version(tmp_path,monkeypatch):
    monkeypatch.setattr(agent,'WORK_DIR',str(tmp_path))
    versions=agent.runtime_versions()
    assert versions['xray_version'] is None
    assert versions['xray_expected_version']=='v26.12.31'


@pytest.mark.parametrize('status',['200','204','301','302'])
def test_successful_http_response_does_not_require_exactly_204(tmp_path,monkeypatch,status):
    (tmp_path/'xray').touch();(tmp_path/'geoip.dat').touch()
    monkeypatch.setattr(agent,'WORK_DIR',str(tmp_path));monkeypatch.setattr(agent,'XRAY_BIN',str(tmp_path/'xray'))
    monkeypatch.setattr(agent,'check_port_open',lambda *a:True)
    class Process:
        def poll(self):return None
        def kill(self):pass
        def wait(self,**kwargs):pass
    monkeypatch.setattr(agent.subprocess,'Popen',lambda *a,**k:Process())
    commands=[]
    def run(cmd,**kwargs):
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd,0,stdout=status+' 11.0',stderr='')
    monkeypatch.setattr(agent.subprocess,'run',run)
    result=agent.test_config_logic(agent.parse_xray_config(vless(type='ws',security='tls')),0)
    assert result['status']=='OK'
    assert result['ping']==11000
    assert result['probe_mode']=='socks5h' and result['mtu_override'] is None
    assert all(cmd[cmd.index('--max-time')+1]=='15' for cmd in commands)
    assert all(cmd[cmd.index('--connect-timeout')+1]=='12' for cmd in commands)


def test_offline_transfer_includes_both_verified_archives(monkeypatch):
    import agent_xray_bridge as bridge
    import agent_bootstrap
    lock=json.loads((Path(__file__).resolve().parents[1]/'agent_runtime.lock.json').read_text())
    calls=[]
    monkeypatch.setattr(agent_bootstrap,'probe',lambda *a:{'arch':'x86_64'})
    monkeypatch.setattr(bridge,'_sftp_bundle',lambda *a:'/tmp/synthetic-transfer')
    def fetch(record,dest,architecture):
        calls.append((record['version'],Path(dest).name))
        return record['assets'][architecture]['sha256']
    monkeypatch.setattr(bridge,'fetch_pinned_archive',fetch)
    commands=[]
    def run(command,timeout):commands.append(command);return True,'ok'
    result=bridge.install_xray_via_main(run,'192.0.2.1',22,'test','',lock)
    assert result[0]=='/var/lib/sonar-agent/.sonar-runtime.zip'
    assert calls==[('v26.12.31','runtime.zip'),('v26.6.27','compat-runtime.zip')]
    assert '.sonar-compat-runtime.zip' in commands[0]


@pytest.mark.parametrize('port',[2083,2096])
def test_distinct_ports_and_ws_early_data_path_are_preserved(port):
    outbound=agent.parse_xray_config('vless://'+UUID+f'@192.0.2.1:{port}?'+urlencode({
        'type':'ws','security':'tls','host':'cdn.fixture.test','sni':'tls.fixture.test',
        'path':'/bzr?ed=2048','insecure':'0','allowInsecure':'0'}))
    assert outbound['settings']['vnext'][0]['port']==port
    assert outbound['settings']['vnext'][0]['address']=='192.0.2.1'
    stream=outbound['streamSettings']
    assert stream['wsSettings']['path']=='/bzr?ed=2048'
    assert stream['wsSettings']['headers']['Host']=='cdn.fixture.test'
    assert stream['tlsSettings']['serverName']=='tls.fixture.test'
    assert stream['tlsSettings']['allowInsecure'] is False


def test_vmess_xhttp_distinct_address_host_and_sni():
    values={'add':'dial.fixture.test','port':'443','id':UUID,'aid':'0','net':'xhttp',
            'tls':'tls','host':'host.fixture.test','sni':'sni.fixture.test','path':'/fixture',
            'allowInsecure':'0'}
    link='vmess://'+base64.b64encode(json.dumps(values).encode()).decode().rstrip('=')
    outbound=agent.parse_xray_config(link)
    assert outbound['settings']['vnext'][0]['address']=='dial.fixture.test'
    assert outbound['streamSettings']['xhttpSettings']['host']=='host.fixture.test'
    assert outbound['streamSettings']['tlsSettings']['serverName']=='sni.fixture.test'
    assert outbound['streamSettings']['tlsSettings']['allowInsecure'] is False


@pytest.mark.asyncio
async def test_probe_result_identifies_selected_agent_without_endpoint_matching(monkeypatch):
    from core import ServerMonitor
    async def send(*args,**kwargs):return {'status':'Unknown','error_code':'TIMEOUT'}
    monkeypatch.setattr(ServerMonitor,'ws_send_command',send)
    ok,result=await ServerMonitor.ws_test_config('192.0.2.9',8080,None,'synthetic-link')
    assert ok
    assert result['measurement_node']=={'ip':'192.0.2.9','port':8080}
    assert result['status']=='Unknown'


def test_flat_conversion_rejects_conflict_and_unsupported_fields_atomically():
    good={'protocol':'vless','settings':{'vnext':[{'address':'safe.example','port':443,
        'users':[{'id':UUID,'encryption':'none'}]}]}}
    variations=[
        {'protocol':'vless','settings':{'address':'different.example','vnext':[{'address':'safe.example','port':443,'users':[{'id':UUID}]}]}},
        {'protocol':'vmess','settings':{'vnext':[{'address':'safe.example','port':443,'users':[{'id':UUID,'alterId':16}]}]}},
        {'protocol':'vless','settings':{'vnext':[{'address':'safe.example','port':443,'users':[{'id':UUID},{'id':'another'}]}]}},
        {'protocol':'trojan','settings':{'servers':[{'address':'safe.example','port':443,'password':'fixture','unmappedField':1}]}},
        {'protocol':'shadowsocks','settings':{'servers':[{'address':'safe.example','port':443,'users':[{'password':'fixture'}]}]}}
    ]
    for bad in variations:
        profile={'outbounds':[copy.deepcopy(good),bad]}
        original=copy.deepcopy(profile)
        with pytest.raises(ValueError,match='XRAY_CONFIG_UNSUPPORTED'):
            agent._normalize_latest_outbounds(profile)
        assert profile==original


@pytest.mark.asyncio
@pytest.mark.parametrize('code',['TIMEOUT','DNS_ERROR','TLS_ERROR','AGENT_BUSY'])
async def test_old_agent_measurement_failure_is_inconclusive(monkeypatch,code):
    from core import ServerMonitor
    async def send(*args,**kwargs):return {'status':'Fail','error_code':code,'ping':0,'jitter':0}
    monkeypatch.setattr(ServerMonitor,'ws_send_command',send)
    ok,result=await ServerMonitor._ws_test_config_unmetered('192.0.2.9',8080,None,'synthetic-link')
    assert ok and result['status']=='Unknown' and result['ping'] is None
