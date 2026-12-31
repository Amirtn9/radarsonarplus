"""Agent repair regressions: real OpenSSL/loopback WSS, mocked remote package I/O."""
import ast
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import agent_bootstrap as bootstrap

ROOT=Path(__file__).resolve().parents[1]
TARGET={'system':'Linux','pkg':'apt','libc':'glibc','arch':'x86_64',
        'python':[3,14],'free':800*1024*1024,'os_id':'ubuntu',
        'implementation':'cpython','free_threaded':False}


class Preflight(unittest.TestCase):
    def test_python_314_pins_and_legacy_pins(self):
        target=bootstrap.target_from_json(TARGET)
        self.assertEqual(target['abi'],'cp314')
        self.assertEqual(bootstrap.requirements_for_target(target),bootstrap.REQUIREMENTS_314)
        for minor in (9,10,11,12,13):
            legacy=bootstrap.target_from_json({**TARGET,'python':[3,minor]})
            self.assertEqual(bootstrap.requirements_for_target(legacy),bootstrap.REQUIREMENTS)
        self.assertEqual(bootstrap.target_from_json({**TARGET,'arch':'aarch64'})['platform'],'manylinux2014_aarch64')

    def test_specific_preflight_failures_not_hidden(self):
        for changes,code in [({'python':[3,15]},'UNSUPPORTED_TARGET'),
                             ({'python':[3,14],'free_threaded':True},'UNSUPPORTED_TARGET'),
                             ({'free':100},'DISK_SPACE_LOW'),
                             ({'python':['3','14']},'PREFLIGHT_INVALID'),
                             ({'free':None},'PREFLIGHT_INVALID')]:
            with self.subTest(changes=changes),self.assertRaisesRegex(ValueError,code):
                bootstrap.probe(lambda *args:(True,'SONAR_PROBE='+json.dumps({**TARGET,**changes})))

    def test_marker_survives_ssh_warning_and_whitespace(self):
        data='sudo: unable to resolve host fixture\n  SONAR_PROBE='+json.dumps(TARGET)+'\n'
        self.assertEqual(bootstrap.probe(lambda *args:(True,data))['py'],'3.14')
        for output in ('SONAR_PROBE={','no marker','SONAR_PROBE={}\nSONAR_PROBE={}'):
            with self.assertRaisesRegex(ValueError,'PREFLIGHT_INVALID'):
                bootstrap.probe(lambda *args:(True,output))

    def test_transport_error_remains_distinct(self):
        with self.assertRaisesRegex(RuntimeError,'SSH_TRANSPORT_UNAVAILABLE'):
            bootstrap.probe(lambda *args:(False,'SSH_TIMEOUT: fixture relay'))

    def test_wheel_resolver_uses_target_pins(self):
        target=bootstrap.target_from_json(TARGET)
        with tempfile.TemporaryDirectory() as temp:
            def fake_run(cmd,**kwargs):
                self.assertIn('--only-binary=:all:',cmd)
                self.assertIn('cp314',cmd)
                for pin in bootstrap.REQUIREMENTS_314:
                    self.assertIn(pin,cmd)
                (Path(temp)/'fixture-1.0-py3-none-any.whl').write_bytes(b'synthetic wheel')
                return subprocess.CompletedProcess(cmd,0,'','')
            with patch.object(bootstrap.subprocess,'run',fake_run):
                manifest=bootstrap.make_wheelhouse(target,temp)
            self.assertEqual(manifest['target'],target)

    def test_direct_fallback_uses_same_target_pins(self):
        calls=[]
        def run(command,timeout=60):
            calls.append(command)
            if 'SONAR_PROBE' in command:
                return True,'SONAR_PROBE='+json.dumps(TARGET)
            if 'SONAR_VENV_PREFLIGHT' in command:
                return True,'SONAR_VENV_READY'
            return True,'OK'
        with patch.object(bootstrap,'cached_wheelhouse',side_effect=RuntimeError('fixture download unavailable')):
            result=bootstrap.install_agent_dependencies(run,'example.invalid',22,'fixture','fixture')
        self.assertIn('.previous-',result)
        direct=next(c for c in calls if c.startswith('timeout 185s'))
        self.assertIn('--only-binary=:all:',direct)
        for pin in bootstrap.REQUIREMENTS_314:
            self.assertIn(pin,direct)

    def test_offline_verifies_exact_staged_interpreter(self):
        calls=[]
        def run(command,timeout=60):
            calls.append(command)
            if 'SONAR_PROBE' in command:return True,'SONAR_PROBE='+json.dumps(TARGET)
            if 'SONAR_VENV_PREFLIGHT' in command:return True,'SONAR_VENV_READY'
            return True,'OK'
        with patch.object(bootstrap,'cached_wheelhouse',return_value={'wheels':{'fixture':'abc'}}),patch.object(bootstrap,'_sftp_bundle',return_value='/tmp/fixture'):
            bootstrap.install_agent_dependencies(run,'example.invalid',22,'fixture','fixture')
        verifier=next(c for c in calls if "SONAR_VERIFY" in c)
        self.assertTrue(verifier.startswith('/opt/sonar-agent-venv.stage-'))
        self.assertIn('/bin/python - ',verifier)


def tls_script(host,directory):
    # Exercise the real template without any root operations or system writes.
    node=next(n for n in ast.parse((ROOT/'agent_deploy.py').read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='agent_tls_setup')
    scope={'ipaddress':ipaddress,'shlex':shlex}
    exec(compile(ast.Module(body=[node],type_ignores=[]),'agent_deploy.py','exec'),scope)
    script=scope['agent_tls_setup'](host).replace('/etc/sonar-agent',str(directory))
    script=script.replace('-o root -g sonar-agent ', '')
    script='\n'.join(line for line in script.splitlines() if not line.strip().startswith('chown root:sonar-agent'))
    return script


@unittest.skipUnless(shutil.which('openssl') and shutil.which('bash'),'requires OpenSSL and bash')
class Identity(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='sonar-test-tls-')
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'identity'

    def provision(self,host='127.0.0.1'):
        return subprocess.run(['bash','-Eeuo','pipefail','-c',tls_script(host,self.path)],
                              capture_output=True,text=True,timeout=40)

    def test_fresh_identity_then_reuse(self):
        first=self.provision();self.assertEqual(first.returncode,0,first.stderr)
        self.assertIn('SONAR_TLS_CREATED',first.stdout)
        key=self.path/'tls.key';cert=self.path/'tls.crt'
        snapshot=key.read_bytes(),cert.read_bytes()
        second=self.provision();self.assertEqual(second.returncode,0,second.stderr)
        self.assertIn('SONAR_TLS_REUSED',second.stdout)
        self.assertEqual(snapshot,(key.read_bytes(),cert.read_bytes()))
        self.assertEqual(key.stat().st_mode & 0o777,0o640)
        self.assertFalse(list(self.path.glob('.identity.*')))

    def test_invalid_key_or_wrong_san_repaired(self):
        self.path.mkdir()
        (self.path/'tls.key').write_text('not a key')
        (self.path/'tls.crt').write_text('not a certificate')
        first=self.provision();self.assertEqual(first.returncode,0,first.stderr)
        before=(self.path/'tls.crt').read_bytes()
        second=self.provision('192.0.2.21');self.assertEqual(second.returncode,0,second.stderr)
        self.assertNotEqual(before,(self.path/'tls.crt').read_bytes())
        cert=str(self.path/'tls.crt')
        check=subprocess.run(['openssl','verify','-CAfile',cert,'-verify_ip','192.0.2.21',cert],capture_output=True)
        wrong=subprocess.run(['openssl','verify','-CAfile',cert,'-verify_ip','127.0.0.1',cert],capture_output=True)
        self.assertNotEqual(wrong.returncode,0)
        self.assertEqual(check.returncode,0)

    def test_symlink_refused(self):
        self.path.mkdir()
        target=Path(self.tmp.name)/'unrelated';target.write_text('untouched')
        (self.path/'tls.key').symlink_to(target)
        result=self.provision()
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(target.read_text(),'untouched')

    def test_new_identity_authenticates_real_loopback_wss(self):
        try:
            import websockets
            import psutil
            import yaml
        except ImportError:
            self.skipTest('requires agent runtime dependencies')
        result=self.provision();self.assertEqual(result.returncode,0,result.stderr)
        import monitor_agent as agent
        server_ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ctx.load_cert_chain(self.path/'tls.crt',self.path/'tls.key')
        client_ctx=ssl.create_default_context(cafile=str(self.path/'tls.crt'))
        token=secrets.token_urlsafe(48)
        async def exercise():
            async with websockets.serve(agent.ws_handler,'127.0.0.1',0,ssl=server_ctx) as server:
                port=server.sockets[0].getsockname()[1]
                async with websockets.connect(f'wss://127.0.0.1:{port}',ssl=client_ctx) as ws:
                    await ws.send(token)
                    await ws.send(json.dumps({'action':'get_stats'}))
                    stats=json.loads(await asyncio.wait_for(ws.recv(),10))
                    self.assertEqual(stats['status'],'Online')
                    self.assertGreater(stats['memory_total_bytes'],0)
                    self.assertEqual(stats['agent_version'],agent.AGENT_VERSION)
                async with websockets.connect(f'wss://127.0.0.1:{port}',ssl=client_ctx) as ws:
                    await ws.send('invalid-fixture')
                    with self.assertRaises(websockets.exceptions.ConnectionClosed):
                        await asyncio.wait_for(ws.recv(),5)
        with patch.object(agent,'AGENT_TOKEN',token):
            asyncio.run(exercise())


if __name__=='__main__':
    unittest.main()
