"""Independent Check-Host ICMP diagnosis, separate from SSH/Agent health."""
from __future__ import annotations
import math
import re
import statistics
import time
import requests
from ip_reputation import public_ip


def _target(host):
    value = str(host).strip()
    ip = public_ip(value)
    if ip:
        return ip
    # Accept a public-looking DNS name for the existing tunnel checker only;
    # reject private literals, single-label names, paths, and query injection.
    if len(value) > 253 or not re.fullmatch(r'(?=.+\.[A-Za-z]{2,63}$)[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+', value):
        return None
    if value.lower().endswith(('.local','.internal','.localhost','.test','.invalid','.example','.onion','.lan','.home','.arpa')):
        return None
    if any(len(part)>63 for part in value.split('.')):
        return None
    return value.lower()


def _get(path, timeout, params=None):
    response = requests.get('https://check-host.net/' + path, params=params,
                            headers={'Accept':'application/json','User-Agent':'RadarSonarPlus'},
                            timeout=timeout, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError('http_error')
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError('invalid_response')
    return data


def _packets(value):
    # Official v1 API: node => [[["OK", seconds, ip], ["TIMEOUT", seconds]]]
    if isinstance(value, list):
        if value and isinstance(value[0], str):
            yield value
        else:
            for item in value:
                yield from _packets(item)


def node_result(node, metadata, value):
    meta = metadata if isinstance(metadata, list) else []
    def label(i):
        return ' '.join(str(meta[i]).split())[:100] if i < len(meta) and isinstance(meta[i], str) else ''
    samples, timeouts, other = [], 0, 0
    for p in _packets(value):
        if p[0] == 'OK' and len(p)>1 and isinstance(p[1], (int,float)) and not isinstance(p[1], bool) and math.isfinite(p[1]) and 0 <= p[1] <= 3600:
            samples.append(p[1]*1000)
        elif p[0] == 'TIMEOUT':
            timeouts += 1
        else:
            other += 1
    state = ('reachable' if samples else 'timeout' if timeouts and not other else
             'pending' if value is None else 'unavailable')
    return {'node':str(node)[:100],'country_code':label(0).upper(),'country':label(1),'city':label(2),
            'state':state,'received':len(samples),'timeouts':timeouts,'other':other,
            'icmp_loss_pct':round(100*timeouts/(len(samples)+timeouts),1) if (samples or timeouts) and not other else None,
            'min_ms':round(min(samples),1) if samples else None,
            'avg_ms':round(statistics.mean(samples),1) if samples else None,
            'max_ms':round(max(samples),1) if samples else None}


def query_ping(host, *, max_nodes=30, budget=20, early_success=False):
    target = _target(host)
    if not target:
        return False, 'آدرس عمومی معتبر نیست.'
    deadline = time.monotonic()+budget
    try:
        raw = _get('check-ping', min(4,budget), {'host':target,'max_nodes':max_nodes})
        rid, nodes = raw.get('request_id'), raw.get('nodes')
        if not isinstance(rid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',rid) or not isinstance(nodes,dict) or not nodes:
            return False, 'Check-Host درخواست معتبر برنگرداند.'
        nodes = dict(list(nodes.items())[:max_nodes])
        results = {}
        attempts = 0
        while time.monotonic()<deadline and attempts<12:
            attempts += 1
            try:
                partial = _get('check-result/'+rid, max(.1,min(4,deadline-time.monotonic())))
                results.update({k:v for k,v in partial.items() if k in nodes and v is not None})
            except (requests.RequestException, ValueError, TypeError):
                pass
            reports = [node_result(n,m,results.get(n)) for n,m in nodes.items()]
            if all(n['state']!='pending' for n in reports) or (early_success and any(n['state']=='reachable' for n in reports)):
                break
            if time.monotonic()<deadline:
                time.sleep(min(1.5,max(0,deadline-time.monotonic())))
        reports = [node_result(n,m,results.get(n)) for n,m in nodes.items()]
        return True, {'source':'Check-Host','target':target,'nodes':reports,'complete':all(n['state']!='pending' for n in reports)}
    except (requests.RequestException,ValueError,TypeError):
        return False, 'Check-Host در دسترس نیست یا پاسخ نامعتبر داد.'


def checkhost_ping(host):
    if not public_ip(host):
        return 'unsupported_target'
    ok, result = query_ping(host,max_nodes=5,budget=9,early_success=True)
    return 'ping_reachable' if ok and any(n['state']=='reachable' for n in result['nodes']) else 'unknown'


def packet_line(n):
    received=n.get('received',0)
    total=received+n.get('timeouts',0)
    cc=str(n.get('country_code') or '').upper()
    flag=''.join(chr(127397+ord(c)) for c in cc) if re.fullmatch('[A-Z]{2}',cc) else '🌐'
    city=''.join(c for c in str(n.get('city') or n.get('country') or cc) if c.isalnum() or c in ' -')[:32]
    label=f'{flag} {city}'
    if n.get('other') or total<1 or n.get('state') not in ('reachable','timeout'):
        return f'⚪ {label} | نامشخص'
    icon='🟢' if received==total else '🟠' if received else '🔴'
    times=[n.get(k) for k in ('min_ms','avg_ms','max_ms')]
    rtt=' | '+' / '.join(f'{t:g}' for t in times)+' ms' if received and all(type(t) in (int,float) and math.isfinite(t) for t in times) else ''
    return f'{icon} {label} | {received}/{total}{rtt}'


def _packet_order(n):
    return n.get('country_code')!='IR',str(n.get('country_code')),str(n.get('city'))


def packet_lines(nodes):
    return [packet_line(n) for n in sorted(nodes,key=_packet_order)]


def format_ping(data, *, iran_only=False):
    if not isinstance(data,dict) or not isinstance(data.get('nodes'),list):
        return 'داده معتبر دریافت نشد.'
    nodes = [n for n in data['nodes'] if not iran_only or n['country_code']=='IR']
    lines = ['🌍 Check-Host | '+('ایران' if iran_only else 'جهانی')+' (ICMP)',
             'حداقل/میانگین/حداکثر RTT برحسب ms؛ پینگ معیار SSH یا وضعیت Agent نیست.',
             f"هدف: {data.get('target','نامشخص')}"]
    if not nodes:
        return '\n'.join(lines+['هیچ نقطه‌ای از ایران در پاسخ API ارائه نشد.' if iran_only else 'نقطه‌ای ارائه نشد.'])
    for n in sorted(nodes,key=_packet_order):
        status = ''
        if n.get('icmp_loss_pct') is not None:
            status+=f" | بی‌پاسخی ICMP: {n['icmp_loss_pct']:g}% ({n['timeouts']}/{n['received']+n['timeouts']})"
        lines.append(packet_line(n)+status)
    if not data['complete']:
        lines.append('⚠️ گزارش جزئی است؛ بعضی نقاط هنوز پاسخ نداده‌اند.')
    return '\n'.join(lines)


def scheduled_loss(data):
    """Pool only complete, multi-vantage ICMP observations, never infer host state."""
    if not isinstance(data,dict) or data.get('complete') is not True:
        return None
    nodes=data.get('nodes')
    if not isinstance(nodes,list) or len(nodes)<3:
        return None
    sent=missed=0
    for node in nodes:
        if not isinstance(node,dict) or node.get('state') not in ('reachable','timeout') or node.get('other')!=0:
            return None
        ok,lost=node.get('received'),node.get('timeouts')
        if any(type(n) is not int or n<0 for n in (ok,lost)) or not 3<=ok+lost<=20:
            return None
        sent+=ok+lost
        missed+=lost
    return round(100*missed/sent,1)


_ICMP_ELIGIBLE="""FROM sonar_icmp_policy p JOIN servers s ON s.id=p.server_id
    AND s.owner_id=p.owner_id AND s.ip=p.target JOIN agent_nodes a ON a.id=s.agent_id
    AND a.ip=s.ip AND a.ws_port=s.ws_port AND a.ssh_port=s.port
    WHERE s.is_active=1 AND a.agent_cert_pem<>'' AND a.agent_token<>''
    AND (s.maintenance_until IS NULL OR s.maintenance_until<=NOW())
    AND sonar_monitor_allowed(s.owner_id,'servers',s.id)
    AND sonar_monitor_allowed(s.owner_id,'agents',s.id)"""


def claim_icmp(db):
    with db.get_connection() as (conn,cur):
        cur.execute("""WITH selected AS (SELECT p.server_id """+_ICMP_ELIGIBLE+"""
            AND p.due<=NOW() ORDER BY p.due,p.server_id LIMIT 2 FOR UPDATE OF p SKIP LOCKED)
            UPDATE sonar_icmp_policy p SET due=NOW()+GREATEST(600,sonar_min_interval(p.owner_id))*INTERVAL '1 second'
            FROM selected WHERE selected.server_id=p.server_id RETURNING p.*""")
        rows=cur.fetchall()
        conn.commit()
        return rows


def check_icmp(db,row):
    from logging_config import redact
    sid,owner=row['server_id'],row['owner_id']
    target=public_ip(row['target'])
    if not target or not db.check_access(owner)[0]:
        return
    query="SELECT s.name,p.*,p.measured>NOW()-2*GREATEST(600,sonar_min_interval(p.owner_id))*INTERVAL '1 second' AS fresh "+_ICMP_ELIGIBLE+" AND p.server_id=%s AND p.owner_id=%s AND p.target=%s AND p.consent_at=%s AND p.due=%s"
    args=(sid,owner,row['target'],row['consent_at'],row['due'])
    if not db.execute(query,args,fetch='one'):
        return
    ok,data=query_ping(target,max_nodes=5,budget=12)
    from psycopg2.extras import Json
    matched=ok and isinstance(data,dict) and data.get('target')==target
    loss=scheduled_loss(data) if matched else None
    results=packet_lines(data['nodes'][:5]) if matched and isinstance(data.get('nodes'),list) and all(isinstance(n,dict) for n in data['nodes']) else []
    with db.get_connection() as (conn,cur):
        cur.execute(query+" AND p.due>NOW() FOR UPDATE OF p",args)
        current=cur.fetchone()
        if not current:
            conn.commit()
            return
        old=current['streak'] if current['fresh'] else 0
        streak=0
        if loss is not None:
            if loss>=25:
                streak=min(2,max(0,old)+1)
            elif loss<=10:
                streak=max(-2,min(0,old)-1)
        alerted=current['alerted']
        if streak==2 or streak==-2:
            alerted=streak==2
        cur.execute("""UPDATE sonar_icmp_policy SET measured=NOW(),results=%s,loss=%s,streak=%s,alerted=%s
            WHERE server_id=%s""",(Json(results),loss,streak,alerted,sid))
        if alerted!=current['alerted']:
            phase='high' if alerted else 'recovery'
            title='⚠️ افزایش بی‌پاسخی ICMP' if alerted else '✅ بهبود پاسخ ICMP'
            name=' '.join(redact(str(current['name'])).split())[:100]
            message=f'{title}\n{name} (#{sid}) | Check-Host\nبی‌پاسخی: {loss:g}% در آخرین نمونه\nفیلتر ICMP هم می‌تواند باعث بی‌پاسخی شود.'
            cur.execute("""INSERT INTO pro_notification_outbox(owner_id,event_key,event_type,message)
                VALUES(%s,%s,%s,%s) ON CONFLICT(event_key) DO NOTHING""",
                (owner,f"quality:{sid}-icmp:{row['due'].isoformat()}",'quality_'+phase,message))
        conn.commit()


async def icmp_job(context=None,db=None):
    import asyncio
    import logging
    if db is None:
        from database import Database
        db=Database()
    async def run(row):
        try:
            await asyncio.to_thread(check_icmp,db,row)
        except Exception as exc:
            logging.getLogger(__name__).warning('ICMP measurement unavailable: %s',type(exc).__name__)
    rows=await asyncio.to_thread(claim_icmp,db)
    await asyncio.gather(*(run(row) for row in rows))


async def icmp_worker(db,stop):
    import asyncio
    import logging
    while not stop.is_set():
        try:
            await icmp_job(db=db)
        except Exception as exc:
            logging.getLogger(__name__).warning('ICMP queue unavailable: %s',type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(),timeout=30)
        except asyncio.TimeoutError:
            pass
