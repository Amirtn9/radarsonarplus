"""Offline behavior checks for the 6.9.11 operational hotfix."""
import ast
import asyncio
from datetime import datetime
import logging
import os
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest.mock import patch, AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class NetworkError(Exception):
    pass


class BadRequest(NetworkError):
    pass


class RetryAfter(Exception):
    def __init__(self, value):
        self.retry_after = value


def load_backup_job():
    # The cron module initializes its DB on import. Test the actual job body with
    # a synthetic context and subprocess, without touching any DB or Telegram.
    node = next(n for n in ast.parse((ROOT / 'cronjobs.py').read_text()).body
                if isinstance(n, ast.AsyncFunctionDef) and n.name == 'auto_backup_send_job')
    scope = dict(asyncio=asyncio, datetime=datetime, logging=logging, os=os,
                 subprocess=subprocess, logger=logging.getLogger('backup-test'),
                 SUPER_ADMIN_ID=1, _ACTIVE_JOB_TYPES=set(), DB_CONFIG={},
                 ContextTypes=types.SimpleNamespace(DEFAULT_TYPE=object),
                 get_jalali_str=lambda: 'test')
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'cronjobs.py', 'exec'), scope)
    return scope


class BackupJobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope = load_backup_job()
        self.paths = []
        self.downloads = []
        self.outcomes = []
        self.errors = types.ModuleType('telegram.error')
        for cls in (NetworkError, BadRequest, RetryAfter):
            setattr(self.errors, cls.__name__, cls)

        async def spawn(*args, **kwargs):
            path = Path(args[args.index('-f') + 1])
            self.paths.append(path)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            path.write_bytes(b'fake dump bytes')
            process = types.SimpleNamespace(returncode=0, wait=AsyncMock(return_value=0))
            return process

        async def send(**kwargs):
            self.assertEqual(kwargs['chat_id'], 1)
            self.downloads.append(kwargs['document'].read())
            if self.outcomes:
                error = self.outcomes.pop(0)
                if error:
                    raise error

        self.context = types.SimpleNamespace(bot=types.SimpleNamespace(send_document=send))
        self.module_patch = patch.dict(sys.modules, {'telegram.error': self.errors})
        self.spawn_patch = patch.object(asyncio, 'create_subprocess_exec', side_effect=spawn)
        self.sleep_patch = patch.object(asyncio, 'sleep', new_callable=AsyncMock)
        for obj in (self.module_patch, self.spawn_patch, self.sleep_patch):
            obj.start()
            self.addCleanup(obj.stop)

    async def run_job(self):
        return await self.scope['auto_backup_send_job'](self.context)

    def verify_cleanup(self):
        self.assertEqual(len(self.paths), 1)
        self.assertFalse(self.paths[0].parent.exists())
        self.assertFalse(self.scope['_ACTIVE_JOB_TYPES'])

    async def test_transient_connect_failure_retries_same_dump_from_start(self):
        self.outcomes = [NetworkError('connection failed'), None]
        self.assertTrue(await self.run_job())
        self.assertEqual(self.downloads, [b'fake dump bytes'] * 2)
        self.verify_cleanup()

    async def test_retry_after_is_honored(self):
        self.outcomes = [RetryAfter(7), None]
        self.assertTrue(await self.run_job())
        asyncio.sleep.assert_awaited_once_with(7)
        self.verify_cleanup()

    async def test_permanent_rejection_is_not_retried(self):
        self.outcomes = [BadRequest('invalid chat')]
        self.assertFalse(await self.run_job())
        self.assertEqual(len(self.downloads), 1)
        self.verify_cleanup()

    async def test_exhausted_network_retries_cleanup(self):
        self.outcomes = [NetworkError('temporary')] * 3
        self.assertFalse(await self.run_job())
        self.assertEqual(len(self.downloads), 3)
        self.verify_cleanup()

    async def test_cancellation_during_upload_propagates_and_cleans_up(self):
        self.outcomes = [asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await self.run_job()
        self.verify_cleanup()

    async def test_failed_dump_is_never_uploaded(self):
        async def spawn(*args, **kwargs):
            path = Path(args[args.index('-f') + 1])
            self.paths.append(path)
            path.write_bytes(b'partial')
            return types.SimpleNamespace(returncode=1, wait=AsyncMock(return_value=1))
        with patch.object(asyncio, 'create_subprocess_exec', side_effect=spawn):
            self.assertFalse(await self.run_job())
        self.assertEqual(self.downloads, [])
        self.verify_cleanup()

    async def test_overlapping_job_is_skipped(self):
        self.scope['_ACTIVE_JOB_TYPES'].add('backup')
        self.assertIsNone(await self.run_job())
        self.assertEqual(self.paths, [])


class EnrollmentTests(unittest.TestCase):
    def test_inventory_states_and_port_mismatch(self):
        from diagnostics import agent_enrollment_status
        server = {'agent_id': 2, 'ip': '192.0.2.1', 'port': 22, 'ws_port': 8080}
        node = {'id': 2, 'ip': '192.0.2.1', 'ssh_port': 22, 'ws_port': 8080,
                'tls_enrolled': True, 'token_configured': True}
        for inventory, expected in (
                ([], 'AGENT_NOT_REGISTERED'),
                ([dict(node, id=1)], 'AGENT_LINK_MISMATCH'),
                ([dict(node, tls_enrolled=False)], 'AGENT_TLS_NOT_ENROLLED'),
                ([dict(node, token_configured=False)], 'AGENT_TOKEN_MISSING'),
                ([dict(node, ws_port=8081)], 'AGENT_PORT_MISMATCH'),
                ([node], 'ENROLLED'),
                ({'unavailable': 'DB'}, 'INVENTORY_UNAVAILABLE')):
            self.assertEqual(agent_enrollment_status(server, inventory), expected)

    def test_port_repair_queues_and_does_not_change_live_port(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import web_operations
        db = types.SimpleNamespace(get_server_for_user=lambda *args: {'ws_port': 8080})
        store = types.SimpleNamespace(db=db)
        app = FastAPI()
        async def guarded(fn, *args, **kwargs):
            return fn(*args, **kwargs)
        app.include_router(web_operations.make_router(store, lambda: 1, guarded, 1))
        with patch.object(web_operations, 'queue_install', return_value=42) as queue:
            client = TestClient(app)
            result = client.post('/api/operations/server/5/agent/re-enroll',
                                 json={'confirmed': True, 'port': 8443})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['job_id'], 42)
            queue.assert_called_once_with(db, 1, 5, 8443, 1)

    def test_agent_probe_write_is_independent_of_host_state(self):
        node = next(n for n in ast.walk(ast.parse((ROOT / 'database.py').read_text()))
                    if isinstance(n, ast.FunctionDef) and n.name == 'update_agent_state')
        scope = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'database.py', 'exec'), scope)
        calls = []
        fake = types.SimpleNamespace(execute=lambda *args: calls.append(args))
        scope['update_agent_state'](fake, 5, status='Offline', last_log='No TLS')
        sql, params = calls[0]
        self.assertIn('last_agent_status', sql)
        self.assertNotIn('last_status=', sql)
        self.assertIn('ELSE agent_last_seen', sql)
        self.assertEqual(params, ('No TLS', 'Offline', 'Offline', '', '', 5))


if __name__ == '__main__':
    unittest.main()
