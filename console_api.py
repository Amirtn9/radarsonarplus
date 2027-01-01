"""Read-only tenant-scoped web console extensions for Sonar 6.5.1.

Never connects to Agent/WebSocket, executes SSH, or changes routing logic.
The portal injects the existing Telegram signed authorization dependency.
"""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from typing import Literal
from operational_history import ssh_select


def safe_status(value):
    status = str(value or 'Unknown').strip()
    if len(status) > 64 or any(mark in status.lower() for mark in ('://','password','token=','authorization','\n')):
        return 'Unknown'
    return status


def when(value):
    # PostgreSQL's legacy TIMESTAMP columns store UTC without an offset. Make
    # that explicit so browsers in Tehran do not shift observations by 3:30.
    from datetime import datetime, timezone
    if isinstance(value,datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc).isoformat()
    return value.isoformat() if hasattr(value, 'isoformat') else value


class TagCreate(BaseModel):
    kind: Literal['server','config']
    rid: int = Field(gt=0)
    tag: str = Field(min_length=1,max_length=32)

class RuleUpdate(BaseModel):
    event: Literal['probe_failure','server_down','recovery']
    action: Literal['notify','digest']
    enabled: bool



def make_router(store, actor, guarded):
    router = APIRouter(prefix='/api/console', tags=['console'])

    @router.post('/tags')
    async def tag_resource(body: TagCreate, uid: int = Depends(actor)):
        def update():
            owner=store.workspace(uid)
            store.add_tag(uid,owner,body.kind,body.rid,body.tag)
            return {'ok':True}
        return await guarded(update)

    @router.post('/rules')
    async def update_rule(body: RuleUpdate, uid: int = Depends(actor)):
        def update():
            owner=store.workspace(uid)
            store.set_rule(uid,owner,body.event,body.action,body.enabled)
            return {'ok':True}
        return await guarded(update)


    @router.get('/servers/{server_id}')
    async def server_details(server_id: int, uid: int = Depends(actor)):
        if server_id < 1: raise HTTPException(status_code=400, detail='Invalid server id')
        def read():
            owner = store.workspace(uid)
            row = store.db.execute(f'''SELECT id,name,ip,port,ws_port,location_type,is_active,
                last_status,last_agent_status,last_cpu,last_ram,last_disk,
                last_checked_at,agent_last_seen,group_id,telemetry,telemetry_at,{ssh_select('servers')},
                EXISTS(SELECT 1 FROM agent_nodes a
                       WHERE a.id=servers.agent_id AND a.ip=servers.ip AND a.ssh_port=servers.port
                       AND a.ws_port=servers.ws_port AND a.agent_cert_pem<>'' AND a.agent_token<>'') AS tls_enrolled
                FROM servers WHERE id=%s AND owner_id=%s''',(server_id,owner),fetch='one')
            if not row: raise HTTPException(status_code=404, detail='Server not found')
            allowed=('id','name','ip','port','ws_port','location_type','is_active',
                     'last_status','last_agent_status','last_cpu','last_ram','last_disk',
                     'last_checked_at','agent_last_seen','group_id','telemetry','telemetry_at','tls_enrolled','ssh','ssh_last_success_at')
            data={key:row.get(key) for key in allowed}
            for field in ('last_status','last_agent_status'):
                data[field] = safe_status(data.get(field))
            data['last_checked_at'] = when(data.get('last_checked_at'))
            # Never return password, agent_token, agent_cert_pem or log text.
            return data
        return await guarded(read)

    def owned_ip(uid, server_id):
        owner = store.workspace(uid)
        row = store.db.execute('SELECT ip FROM servers WHERE id=%s AND owner_id=%s',
                               (server_id,owner),fetch='one')
        if not row:
            raise HTTPException(status_code=404, detail='Server not found')
        return row['ip']

    @router.post('/servers/{server_id}/ip-reputation')
    async def server_ip_reputation(server_id: int, uid: int = Depends(actor)):
        from ip_reputation import lookup_routed_ip, format_reputation
        def read():
            report = lookup_routed_ip(owned_ip(uid, server_id))
            return {**report, 'text':format_reputation(report)}
        return await guarded(read)

    @router.post('/servers/{server_id}/network-check')
    async def server_network_check(server_id: int, uid: int = Depends(actor)):
        from network_diagnostics import query_ping, format_ping
        def read():
            ok, report = query_ping(owned_ip(uid, server_id))
            return {'status':'ok' if ok else 'unknown',
                    'text':format_ping(report) if ok else report}
        return await guarded(read)

    @router.get('/servers/{server_id}/history')
    async def server_history(server_id:int,uid:int=Depends(actor)):
        def read():
            owner=store.workspace(uid)
            if not store.db.execute('SELECT id FROM servers WHERE id=%s AND owner_id=%s',(server_id,owner),fetch='one'):
                raise HTTPException(status_code=404,detail='Server not found')
            checks=store.db.execute("""SELECT state,error_code,attempted_at,completed_at FROM server_ssh_checks
                WHERE server_id=%s AND owner_id=%s ORDER BY id DESC LIMIT 20""",(server_id,owner),fetch='all')
            observations=store.db.execute('SELECT created_at,CASE WHEN cpu BETWEEN 0 AND 100 THEN cpu END AS cpu,CASE WHEN ram BETWEEN 0 AND 100 THEN ram END AS ram,CASE WHEN disk BETWEEN 0 AND 100 THEN disk END AS disk FROM server_stats WHERE server_id=%s ORDER BY created_at DESC LIMIT 20',(server_id,),fetch='all')
            incidents=store.db.execute("""SELECT id,title,status,opened_at,updated_at FROM pro_incidents
                WHERE owner_id=%s AND resource_type='server' AND resource_id=%s ORDER BY updated_at DESC,id DESC LIMIT 20""",(owner,server_id),fetch='all')
            return {'checks':checks,'observations':observations,'incidents':incidents,'limit':20}
        return await guarded(read)

    @router.get('/configs/{config_id}')
    async def config_details(config_id: int, uid: int = Depends(actor)):
        if config_id < 1: raise HTTPException(status_code=400, detail='Invalid config id')
        def read():
            owner = store.workspace(uid)
            row = store.db.execute('''SELECT id,name,type,last_status,last_ping,
                last_jitter,last_speed_up,last_speed_down,quality_score,added_at,monitoring_enabled
                FROM tunnel_configs WHERE id=%s AND owner_id=%s''',(config_id,owner),fetch='one')
            if not row: raise HTTPException(status_code=404, detail='Config not found')
            allowed=('id','name','type','last_status','last_ping','last_jitter',
                     'last_speed_up','last_speed_down','quality_score','added_at','monitoring_enabled')
            data={key:row.get(key) for key in allowed}
            data['last_status'] = safe_status(data.get('last_status'))
            # Deliberately exclude raw links/subscription and credentials.
            return data
        return await guarded(read)

    @router.get('/channels')
    async def notification_channels(uid: int = Depends(actor)):
        def read():
            owner = store.workspace(uid)
            rows = store.db.execute('''SELECT id,name,usage_type,topic_id,chat_id
                FROM channels WHERE owner_id=%s ORDER BY id DESC LIMIT 80''',(owner,),fetch='all')
            return [{'id':r['id'],'name':r['name'] or 'کانال بدون نام',
                     'usage_type':r['usage_type'] or 'all','topic_id':r['topic_id'],
                     'chat_hint':'…'+str(r['chat_id'] or '')[-4:]} for r in rows]
        return await guarded(read)

    @router.get('/activity')
    async def activity(uid: int = Depends(actor), limit: int = Query(default=25,ge=1,le=50)):
        def read():
            owner = store.workspace(uid)
            events=store.db.execute('''SELECT actor_id,event,created_at FROM pro_audit
                WHERE owner_id=%s ORDER BY id DESC LIMIT %s''',(owner,limit),fetch='all')
            return [{'actor_id':int(r['actor_id']),'event':safe_status(r['event']),
                     'time':when(r['created_at'])} for r in events]
        return await guarded(read)

    return router
