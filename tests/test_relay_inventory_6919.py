"""Admin fleet approval regressions; no network to actual Agents or any VPS."""
from contextlib import contextmanager
from types import SimpleNamespace
import unittest

import monitor_fleet


class FakeConnection:
    def __init__(self):
        self.commits=0
        self.rollbacks=0
        self.applied=[]
        self.pending=[]

    def commit(self):
        self.commits+=1
        self.applied.extend(self.pending)
        self.pending.clear()

    def rollback(self):
        self.rollbacks+=1
        self.pending.clear()


class FakeCursor:
    def __init__(self,conn,servers):
        self.conn=conn
        self.servers=servers
        self.statements=[]
        self.result=None
        self.rowcount=0

    def execute(self,query,params=()):
        self.statements.append((query,params))
        self.result=None
        if query.startswith('SELECT s.id,s.owner_id FROM servers'):
            # Identity is part of the SQL join, not just the existence of a token.
            server=self.servers.get(params[0])
            if server and server['enrolled']:
                self.result={'id':params[0],'owner_id':server['owner']}
        elif query.startswith('SELECT 1 FROM monitor_fleet_nodes'):
            server=self.servers.get(params[0])
            if server and server['offered'] and server['owner']==params[1]:
                self.result={'ok':1}
        elif query.startswith('INSERT INTO monitor_fleet_nodes'):
            self.conn.pending.append(('enable',params))
        elif query.startswith('SELECT s.id,s.owner_id,f.offered_by'):
            server=self.servers.get(params[0])
            if server:
                self.result={'id':params[0],'owner_id':server['owner'],'offered_by':server['owner']}
        elif query.startswith('UPDATE monitor_fleet_nodes SET enabled=FALSE'):
            self.conn.pending.append(('disable',params))
            self.rowcount=1

    def fetchone(self):
        return self.result


class FakeDB:
    def __init__(self):
        self.conn=FakeConnection()
        self.cursor=FakeCursor(self.conn,{
            1:{'owner':901,'enrolled':True,'offered':False},
            2:{'owner':202,'enrolled':True,'offered':True},
            3:{'owner':203,'enrolled':True,'offered':False},
            4:{'owner':901,'enrolled':False,'offered':False},
        })
        self.reads=[]

    @contextmanager
    def get_connection(self):
        try:
            yield self.conn,self.cursor
        except Exception:
            self.conn.rollback()
            raise

    def execute(self,query,params=None,fetch=None):
        self.reads.append((query,params,fetch))
        return [{'id':2,'name':'Test node','location_type':'ext','offered':True,'approved':False}]


class ApprovalTests(unittest.TestCase):
    def test_admin_and_already_authorized_agent_can_be_approved_together(self):
        db=FakeDB()
        self.assertEqual(monitor_fleet.approve_many(db,901,[2,1,2],True),2)
        self.assertEqual(db.conn.commits,1)
        self.assertEqual(db.conn.applied,[('enable',(1,901,901,True)),('enable',(2,202,901,False))])
        query=db.cursor.statements[0][0]
        self.assertIn('a.ip=s.ip AND a.ssh_port=s.port AND a.ws_port=s.ws_port',query)

    def test_mixed_unauthorized_agent_rolls_back_entire_selection(self):
        db=FakeDB()
        with self.assertRaises(PermissionError):
            monitor_fleet.approve_many(db,901,[1,3],True)
        self.assertEqual(db.conn.commits,0)
        self.assertEqual(db.conn.rollbacks,1)
        self.assertFalse(db.conn.applied)

    def test_unenrolled_agent_rolls_back_entire_selection(self):
        db=FakeDB()
        with self.assertRaises(ValueError):
            monitor_fleet.approve_many(db,901,[1,4],True)
        self.assertEqual(db.conn.commits,0)
        self.assertFalse(db.conn.applied)

    def test_disabling_is_atomic_and_does_not_remove_installation(self):
        db=FakeDB()
        self.assertEqual(monitor_fleet.approve_many(db,901,[1,2],False),2)
        self.assertEqual(db.conn.commits,1)
        self.assertEqual(db.conn.applied,[('disable',(1,)),('disable',(2,))])
        self.assertTrue(all('DELETE FROM servers' not in q for q,_ in db.cursor.statements))

    def test_invalid_selection_never_mutates(self):
        for ids in ([],[0],[1,-2],list(range(1,32))):
            db=FakeDB()
            with self.assertRaises(ValueError):monitor_fleet.approve_many(db,901,ids,True)
            self.assertFalse(db.cursor.statements)

    def test_single_approval_uses_same_transaction(self):
        db=FakeDB()
        monitor_fleet.approve(db,901,2,True)
        self.assertEqual(db.conn.commits,1)
        self.assertEqual(db.conn.applied,[('enable',(2,202,901,False))])

    def test_http_admin_boundary_and_owner_listing(self):
        try:
            from fastapi import FastAPI,HTTPException
            from fastapi.testclient import TestClient
            from fleet_api import make_router
        except ImportError as error:
            self.skipTest(str(error))
        db=FakeDB()
        actor_id=202
        async def actor():return actor_id
        async def guarded(fn,*args,**kwargs):
            try:return fn(*args,**kwargs)
            except PermissionError:raise HTTPException(status_code=403,detail='Not authorized')
            except ValueError:raise HTTPException(status_code=400,detail='Invalid request')
        app=FastAPI()
        app.include_router(make_router(SimpleNamespace(db=db),actor,guarded,901))
        client=TestClient(app)
        self.assertEqual(client.post('/api/fleet/approve',json={'server_ids':[1],'enabled':True}).status_code,403)
        self.assertFalse(db.conn.applied)
        self.assertEqual(client.get('/api/fleet/share-candidates').status_code,200)
        query,params,_=db.reads[-1]
        self.assertIn('WHERE s.owner_id=%s',query)
        self.assertEqual(params,(202,))
        actor_id=901
        self.assertEqual(client.post('/api/fleet/approve',json={'server_ids':[1,3],'enabled':True}).status_code,403)
        self.assertFalse(db.conn.applied)
        response=client.post('/api/fleet/approve',json={'server_ids':[1,2],'enabled':True})
        self.assertEqual(response.json(),{'ok':True,'count':2})
        self.assertEqual(db.conn.commits,1)
