"""Offline vault, independent key refresh, HTTP authorization and log-repair regressions."""
from __future__ import annotations

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import agent_bootstrap as bootstrap
import ip_reputation as rep
import provider_keys as vault
import settings
from cryptography.fernet import Fernet

IP = '8.8.8.8'
KEY1 = 'fixture-provider-key-ONE'
KEY2 = 'fixture-provider-key-TWO'


class ProviderVault(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.secret=self.root/'secret.key'
        self.secret.write_bytes(Fernet.generate_key())
        self.secret.chmod(0o600)
        for context in (patch.object(settings,'STATE_DIR',str(self.root)),
                        patch.object(settings,'KEY_FILE',str(self.secret)),
                        patch.dict(os.environ,{env:'' for _,env,_ in vault.PROVIDERS.values()})):
            context.start()
            self.addCleanup(context.stop)
        rep._CACHE.clear()
        self.addCleanup(rep._CACHE.clear)

    def test_write_only_encrypted_and_private(self):
        result=vault.update_key('ipqs','save',KEY1)
        self.assertNotIn(KEY1,json.dumps(result))
        self.assertEqual(vault.credentials()['ipqs'],(KEY1,'managed'))
        path=self.root/'ip_provider_keys.enc'
        self.assertNotIn(KEY1.encode(),path.read_bytes())
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        self.assertEqual(vault.statuses(),result)
        self.assertEqual(vault.credentials()['iplocation'],('','not_configured'))

    def test_clear_legacy_and_restore_environment(self):
        with patch.dict(os.environ,{'SONAR_PROXYCHECK_API_KEY':KEY1}):
            self.assertEqual(vault.credentials()['proxycheck'],(KEY1,'environment'))
            vault.update_key('proxycheck','save',KEY2)
            self.assertEqual(vault.credentials()['proxycheck'],(KEY2,'managed'))
            vault.update_key('proxycheck','clear')
            self.assertEqual(vault.credentials()['proxycheck'],('','cleared'))
            vault.update_key('proxycheck','environment')
            self.assertEqual(vault.credentials()['proxycheck'],(KEY1,'environment'))

    def test_concurrent_updates_preserve_all_providers(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda slug:vault.update_key(slug,'save',KEY1+slug),vault.PROVIDERS))
        self.assertTrue(all(vault.credentials()[slug]==(KEY1+slug,'managed') for slug in vault.PROVIDERS))

    def test_corrupt_missing_key_and_symlink_fail_closed(self):
        vault.update_key('ipqs','save',KEY1)
        path=self.root/'ip_provider_keys.enc'
        original=path.read_bytes()
        self.secret.unlink()
        self.assertEqual(vault.credentials()['ipqs'],('','unavailable'))
        with self.assertRaises(vault.VaultUnavailable):vault.update_key('ipqs','save',KEY2)
        self.assertEqual(path.read_bytes(),original)
        path.unlink()
        other=self.root/'other';other.write_text('untouched')
        path.symlink_to(other)
        with self.assertRaises(vault.VaultUnavailable):vault.update_key('ipqs','save',KEY2)
        self.assertEqual(other.read_text(),'untouched')

    def test_value_validation_does_not_echo(self):
        for value in ('','a b','\x00',KEY1*600,[],123):
            with self.assertRaises(ValueError) as ctx:vault.update_key('ipqs','save',value)
            self.assertNotIn(KEY1,str(ctx.exception))
        self.assertFalse((self.root/'ip_provider_keys.enc').exists())

    def test_lookup_refresh_and_public_ip_only(self):
        vault.update_key('proxycheck','save',KEY1)
        sent=[]
        def query(ip,key=None):
            sent.append(key)
            result=rep._empty('ProxyCheck.io','ok')
            result.update(risk_score=3,operator='provider echoes '+str(key))
            return result
        with patch.object(rep,'_proxycheck',side_effect=query):
            a=rep.lookup_ip(IP,include_ipqs=False)
            self.assertNotIn(KEY1,str(a))
            rep.lookup_ip(IP,include_ipqs=False)
            self.assertEqual(sent,[KEY1])
            vault.update_key('proxycheck','save',KEY2)
            b=rep.lookup_ip(IP,include_ipqs=False)
            self.assertNotIn(KEY2,str(b))
            vault.update_key('proxycheck','clear')
            rep.lookup_ip(IP,include_ipqs=False)
            rep.lookup_ip('127.0.0.1',include_ipqs=False)
            self.assertEqual(sent,[KEY1,KEY2,''])

    def test_http_real_router_rejects_nonadmin_and_never_echoes_key(self):
        try:
            from fastapi import FastAPI,Header,HTTPException
            from fastapi.testclient import TestClient
            from provider_key_api import router_for
        except ImportError:
            self.skipTest('FastAPI test runtime unavailable')
        async def actor(x_actor: str=Header(default='')):
            if not x_actor:raise HTTPException(401,'missing auth')
            return int(x_actor)
        app=FastAPI()
        app.include_router(router_for(actor,123))
        with TestClient(app) as client:
            path='/api/admin/ip-provider-keys'
            self.assertEqual(client.get(path).status_code,401)
            self.assertEqual(client.get(path,headers={'X-Actor':'456'}).status_code,403)
            data={'provider':'ipqs','action':'save','key':KEY1}
            self.assertEqual(client.post(path,json=data,headers={'X-Actor':'456'}).status_code,403)
            self.assertEqual(vault.credentials()['ipqs'],('','not_configured'))
            response=client.post(path,json=data,headers={'X-Actor':'123'})
            self.assertEqual(response.status_code,200)
            self.assertNotIn(KEY1,response.text)
            read=client.get(path,headers={'X-Actor':'123'})
            self.assertNotIn(KEY1,read.text)
            self.assertTrue(any(x['status']=='managed' for x in read.json()))
            invalid=client.post(path,json={**data,'key':KEY1+' secret'},headers={'X-Actor':'123'})
            self.assertEqual(invalid.status_code,400)
            self.assertNotIn(KEY1,invalid.text)
            self.assertEqual(client.post(path,content=KEY1*1000,headers={'X-Actor':'123'}).status_code,413)
            self.assertEqual(vault.credentials()['ipqs'],(KEY1,'managed'))


class AgentAndTransport(unittest.TestCase):
    def test_agent_probe_uses_safe_alternate_command_on_missing_marker(self):
        target={'system':'Linux','arch':'x86_64','libc':'glibc','python':[3,12],
                'pkg':'apt','free':1024**3}
        seen=[]
        def run(command,timeout):
            seen.append(command)
            return True,'missing marker' if len(seen)==1 else 'SONAR_PROBE='+json.dumps(target)
        self.assertEqual(bootstrap.probe(run)['py'],'3.12')
        self.assertTrue(seen[0].startswith('python3 - <<'))
        self.assertTrue(seen[1].startswith('python3 -c '))
        self.assertEqual(len(seen),2)

    def test_agent_unsupported_target_never_retried(self):
        with patch.object(bootstrap,'target_from_json',side_effect=ValueError('UNSUPPORTED_TARGET: unsupported')) as check:
            with self.assertRaisesRegex(ValueError,'UNSUPPORTED_TARGET'):
                bootstrap.probe(lambda *_:(True,'SONAR_PROBE={}'))
            check.assert_called_once()

    def test_global_relay_auth_failures_not_retried(self):
        # Load just the pure predicate so source-only runtimes need no Paramiko.
        import ast
        p=Path(__file__).resolve().parents[1]/'ssh_relay.py'
        tree=ast.parse(p.read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='retryable_relay_error')
        env={'retryable_direct_error':lambda _:False}
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(p),'exec'),env)
        check=env['retryable_relay_error']
        self.assertTrue(check(PermissionError('RELAY_AGENT_NOT_ENROLLED'),'AUTH_FAILED'))
        self.assertFalse(check(PermissionError('AUTHENTICATION FAILED via relay timeout'),'AUTH_FAILED'))
        self.assertFalse(check(PermissionError('HOST_KEY_CHANGED'),'SSH_TIMEOUT'))
        self.assertTrue(check(ConnectionError('RELAY_NOT_READY'),'SSH_CONNECTION_FAILED'))


if __name__=='__main__':
    unittest.main()

class ShutdownAndDelivery(unittest.TestCase):
    def test_web_stop_signals_all_workers_before_waiting(self):
        import ast
        from types import SimpleNamespace
        from unittest.mock import Mock
        root=Path(__file__).resolve().parents[1]
        tree=ast.parse((root/'pro_portal.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='stop_web_agent_queue')

        async def run():
            first=asyncio.Event();second=asyncio.Event();finished=[]
            async def worker():
                await first.wait()
                await second.wait()
                finished.append(True)
            state=SimpleNamespace(web_agent_stop=first,enterprise_stop=second,
                                  web_agent_task=asyncio.create_task(worker()),
                                  enterprise_tasks=[asyncio.create_task(worker())])
            env={'app':SimpleNamespace(state=state),'asyncio':asyncio,'log':Mock()}
            exec(compile(ast.Module(body=[node],type_ignores=[]),'shutdown','exec'),env)
            await asyncio.wait_for(env['stop_web_agent_queue'](),timeout=1)
            self.assertEqual(len(finished),2)
            env['log'].warning.assert_not_called()
        asyncio.run(run())

    def test_key_changes_require_step_up(self):
        import ast
        from types import SimpleNamespace
        root=Path(__file__).resolve().parents[1]
        tree=ast.parse((root/'control_api.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='destructive_request')
        env={}
        exec(compile(ast.Module(body=[node],type_ignores=[]),'stepup','exec'),env)
        request=SimpleNamespace(method='POST',url=SimpleNamespace(path='/api/admin/ip-provider-keys'))
        self.assertTrue(env['destructive_request'](request))
        request.method='GET'
        self.assertFalse(env['destructive_request'](request))
