"""Authenticated administrator-only provider credential endpoints."""
import asyncio
import json
import logging
from fastapi import APIRouter, Depends, HTTPException, Request

log = logging.getLogger(__name__)


def router_for(actor,admin_id):
    router=APIRouter(prefix='/api/admin')

    @router.get('/ip-provider-keys')
    async def ip_provider_key_status(uid:int=Depends(actor)):
        if not admin_id or uid != admin_id:
            raise HTTPException(status_code=403,detail='Only the main administrator may manage provider keys')
        from provider_keys import statuses
        return await asyncio.to_thread(statuses)


    @router.post('/ip-provider-keys')
    async def ip_provider_key_update(request:Request,uid:int=Depends(actor)):
        # Do not use a validation model that echoes invalid secret input in 422 responses.
        if not admin_id or uid != admin_id:
            raise HTTPException(status_code=403,detail='Only the main administrator may manage provider keys')
        from provider_keys import update_key,VaultUnavailable
        data=bytearray()
        async for chunk in request.stream():
            if len(data)+len(chunk)>4096:
                raise HTTPException(status_code=413,detail='Request too large')
            data.extend(chunk)
        try:
            payload=json.loads(data)
            if not isinstance(payload,dict) or set(payload)-{'provider','action','key'}:
                raise ValueError
            provider=payload.get('provider');action=payload.get('action')
            if not isinstance(provider,str) or not isinstance(action,str):
                raise ValueError
        except (ValueError,TypeError,UnicodeError):
            raise HTTPException(status_code=400,detail='درخواست نامعتبر است') from None
        try:
            result=await asyncio.to_thread(update_key,provider,action,payload.get('key'))
        except ValueError:
            raise HTTPException(status_code=400,detail='کلید یا عملیات نامعتبر است؛ کلید بدون فاصله وارد شود.') from None
        except VaultUnavailable:
            raise HTTPException(status_code=503,detail='مخزن رمزگذاری‌شده در دسترس نیست؛ کلید تغییر نکرد.') from None
        # Response is metadata only. Audit the provider/action, never its key value.
        log.info('IP provider credential changed: provider=%s action=%s',provider,action)
        return {'ok':True,'providers':result}
    return router
