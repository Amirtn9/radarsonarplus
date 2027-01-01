"""Public-IP intelligence; provider opinions, never proof of abuse.

Only explicit reputation/datacenter actions call these services. No credentials,
SSH material, or user information are sent. Results are short-lived in memory.
"""
from __future__ import annotations

import ipaddress
import hashlib
import logging
import math
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
import json
import unicodedata

import requests
from provider_keys import credentials

# IPQS and some legacy APIs carry keys in HTTPS paths/query strings.
logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)

_CACHE = OrderedDict()
_LOCK = threading.RLock()
_IN_FLIGHT = set()
_SLOTS = threading.BoundedSemaphore(4)
_FLAGS = ('proxy', 'vpn', 'tor', 'hosting', 'anonymous', 'compromised', 'scraper')
_TOR_LOCK = threading.Lock()
_TOR_CACHE = None


def public_ip(value):
    try:
        ip = ipaddress.ip_address(str(value).strip())
        if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, 'ipv4_mapped', None):
            return None
        return str(ip) if '%' not in str(ip) else None
    except ValueError:
        return None


def _safe(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return ' '.join(''.join(c for c in str(value) if unicodedata.category(c) not in ('Cc','Cf')).split())[:160] or None
    return None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _score(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and 0 <= value <= 100 else None


def _flag(value):
    return value if isinstance(value, bool) else None


def _empty(provider, status):
    return {'provider': provider, 'status': status,
            'checked_at': None if status=='not_configured' else datetime.now(timezone.utc).isoformat(),
            'risk_score': None, 'fraud_score': None, 'abuse_score': None, 'confidence': None,
            'network': {}, 'detections': {}, 'operator': None, 'evidence': {}}


def _request_bytes(url, params, *, headers=None, limit=262144, json_body=None):
    try:
        deadline = time.monotonic()+12
        method = requests.post if json_body is not None else requests.get
        body = {'json': json_body} if json_body is not None else {}
        with method(url, params=params, headers=headers or {'Accept': 'application/json'},
                    timeout=(3, 5), allow_redirects=False, stream=True, **body) as response:
            if response.status_code == 429:
                return None, 'quota'
            if response.status_code in (401, 403):
                return None, 'denied'
            if response.status_code != 200:
                return None, 'unavailable'
            data = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                data.extend(chunk)
                if len(data) > limit:
                    return None, 'invalid_response'
                if time.monotonic()>deadline:
                    return None, 'unavailable'
            return bytes(data), 'ok'
    except (requests.RequestException, ValueError, TypeError):
        return None, 'unavailable'


def _request(url, params, *, headers=None, json_body=None):
    extra = {'json_body':json_body} if json_body is not None else {}
    data,status = _request_bytes(url,params,headers=headers,**extra)
    if data is None:return None,status
    try:
        payload = json.loads(data)
        return (payload, 'ok') if isinstance(payload, dict) else (None, 'invalid_response')
    except (ValueError,TypeError):
        return None,'invalid_response'


def _count(value):
    return value if type(value) is int and 0<=value<=10**12 else None


def _same_ip(value,ip):
    return public_ip(value)==ip



def _proxycheck(ip, key=None):
    result = _empty('ProxyCheck.io', 'unavailable')
    params = {'tag': '0'}
    key = credentials()['proxycheck'][0] if key is None else key
    if key:
        params['key'] = key
    raw, status = _request('https://proxycheck.io/v3/' + quote(ip, safe=':'), params)
    result['status'] = status
    if raw is None:
        return result
    if raw.get('status') not in ('ok', 'warning'):
        result['status'] = 'denied' if raw.get('status') == 'denied' else 'unavailable'
        return result
    item = _dict(raw.get(ip))
    if not item:
        result['status'] = 'invalid_response'
        return result
    net, loc, detections = map(_dict, (item.get('network'), item.get('location'), item.get('detections')))
    operator = _dict(item.get('operator'))
    result.update(risk_score=_score(detections.get('risk')), confidence=_score(detections.get('confidence')),
                  detections={k: _flag(detections.get(k)) for k in _FLAGS},
                  network={**{k: _safe(net.get(k)) for k in ('asn','provider','organisation','type','range')},
                           **{k: _safe(loc.get(k)) for k in ('country_name','country_code','city_name')}},
                  operator=_safe(operator.get('name')))
    history=item.get('attack_history')
    if isinstance(history,dict) and history and all(_count(v) is not None for v in history.values()):
        result['evidence']['attack_count']=sum(history.values())
    if result['risk_score'] is None and not any(v is not None for v in result['detections'].values()):
        result['status'] = 'partial'
    return result


def _ipqs(ip, key=None):
    key = credentials()['ipqs'][0] if key is None else key
    if not key:
        return _empty('IPQualityScore', 'not_configured')
    result = _empty('IPQualityScore', 'unavailable')
    raw, status = _request('https://ipqualityscore.com/api/json/ip/' + quote(key, safe='') + '/' + quote(ip, safe=':'), {'strictness': 1})
    result['status'] = status
    if raw is None:
        return result
    if raw.get('success') is not True:
        result['status'] = 'unavailable'
        return result
    result.update(fraud_score=_score(raw.get('fraud_score')),
                  detections={k: _flag(raw.get(k)) for k in ('proxy','vpn','tor','active_vpn','active_tor','recent_abuse','bot_status','frequent_abuser','high_risk_attacks','security_scanner')},
                  network={'provider': _safe(raw.get('ISP')), 'asn': _safe(raw.get('ASN')),
                           'type': _safe(raw.get('connection_type')), 'country_code': _safe(raw.get('country_code')),
                           'city_name': _safe(raw.get('city'))})
    if result['fraud_score'] is None:
        result['status'] = 'partial'
    return result


def _abuseipdb(ip, key=None):
    key = credentials()['abuseipdb'][0] if key is None else key
    result=_empty('AbuseIPDB','not_configured' if not key else 'unavailable')
    if not key:return result
    raw,status=_request('https://api.abuseipdb.com/api/v2/check',{'ipAddress':ip,'maxAgeInDays':90},
                        headers={'Accept':'application/json','Key':key})
    result['status']=status
    if raw is None:return result
    data=_dict(raw.get('data'))
    if not _same_ip(data.get('ipAddress'),ip) or data.get('isPublic') is not True:
        result['status']='invalid_response';return result
    result.update(abuse_score=_score(data.get('abuseConfidenceScore')),
                  network={'type':_safe(data.get('usageType')),'provider':_safe(data.get('isp')),
                           'country_code':_safe(data.get('countryCode'))},
                  detections={'tor':_flag(data.get('isTor'))},
                  evidence={'total_reports':_count(data.get('totalReports')),
                            'distinct_reporters':_count(data.get('numDistinctUsers')),
                            'last_reported_at':_safe(data.get('lastReportedAt')),'window_days':90})
    if result['abuse_score'] is None:result['status']='partial'
    return result


def _ipinfo(ip, key=None):
    key = credentials()['ipinfo'][0] if key is None else key
    result=_empty('IPinfo','not_configured' if not key else 'unavailable')
    if not key:return result
    raw,status=_request('https://api.ipinfo.io/lookup/'+quote(ip,safe=':'),{'token':key})
    result['status']=status
    if raw is None:return result
    if not _same_ip(raw.get('ip'),ip):
        result['status']='invalid_response';return result
    net,geo,anon=map(_dict,(raw.get('as'),raw.get('geo'),raw.get('anonymous')))
    result.update(network={'asn':_safe(net.get('asn')),'provider':_safe(net.get('name')),
                           'type':_safe(net.get('type')),'country_name':_safe(geo.get('country')),
                           'country_code':_safe(geo.get('country_code')),'city_name':_safe(geo.get('city'))},
                  detections={**{k:_flag(anon.get('is_'+k)) for k in ('vpn','proxy','tor','relay','res_proxy')},
                              'hosting':_flag(raw.get('is_hosting')),'anonymous':_flag(raw.get('is_anonymous'))},
                  operator=_safe(anon.get('name')))
    if not any(v is not None for v in result['detections'].values()):result['status']='partial'
    return result


def _iplocation(ip, key=None):
    """Official IPLocation.net v2, not a scrape of its public lookup page."""
    key = credentials()['iplocation'][0] if key is None else key
    result = _empty('IPLocation.net', 'not_configured' if not key else 'unavailable')
    if not key:
        return result
    raw, status = _request('https://api.iplocation.net/v2/proxy-check', {},
                           headers={'Accept':'application/json','Authorization':'Bearer '+key},
                           json_body={'ip':ip})
    result['status'] = status
    if raw is None:
        return result
    code = str(raw.get('response_code'))
    if code != '200':
        result['status'] = {'429':'quota','401':'denied','403':'denied'}.get(code,'invalid_response')
        return result
    if not _same_ip(raw.get('ip'),ip):
        result['status'] = 'invalid_response'
        return result
    details = _dict(raw.get('proxy_details'))

    def value(name, normalizer):
        # Duplicate fields are documented at both levels; do not resolve contradictory data by guessing.
        top, nested = normalizer(raw.get(name)), normalizer(details.get(name))
        if top is not None and nested is not None and top != nested:
            return None
        return top if top is not None else nested

    def numeric(v):
        # The documented score and age are strings, unlike the other providers.
        if isinstance(v,str) and len(v)<=16 and v.isascii() and v.replace('.', '', 1).isdigit():
            v = float(v) if '.' in v else int(v)
        return v

    def label(v):
        v = _safe(v)
        return v if v and v.casefold() not in ('-','unknown','n/a','none','null','not detected') else None

    result['fraud_score'] = value('fraud_score',lambda v:_score(numeric(v)))
    result['detections'] = {flag:value('is_'+flag,_flag) for flag in ('proxy','vpn','tor')}
    result['operator'] = value('provider',label)
    result['evidence'] = {'proxy_type':value('proxy_type',label),
                          'threat':value('threat',label),
                          'last_seen_days':value('last_seen_days',lambda v:_count(numeric(v)))}
    # "result" describes a matching active proxy-list record, not a universal VPN/Proxy flag.
    if result['fraud_score'] is None or not any(v is not None for v in result['detections'].values()):
        result['status'] = 'partial'
    return result


def _ripestat(ip):
    result=_empty('RIPEstat','unavailable')
    raw,status=_request('https://stat.ripe.net/data/network-info/data.json',{'resource':ip})
    result['status']=status
    if raw is None:return result
    data=_dict(raw.get('data'))
    prefix=data.get('prefix');asns=data.get('asns')
    try:
        valid=isinstance(prefix,str) and '/' in prefix and ipaddress.ip_address(ip) in ipaddress.ip_network(prefix,strict=True)
    except (ValueError,TypeError):valid=False
    if raw.get('status')!='ok' or not valid or not isinstance(asns,list):
        result['status']='partial';return result
    values=[]
    for value in asns[:12]:
        if type(value) in (str,int) and str(value).isascii() and str(value).isdigit() and len(str(value))<=10 and 0<int(value)<=4294967295:
            values.append('AS'+str(int(value)))
    result['network']={'range':str(prefix),'asn':', '.join(dict.fromkeys(values)) or None}
    # Never infer a single origin from a truncated or partially parsed list.
    if not values or len(values)!=len(asns):result['status']='partial'
    return result


def _tor_list():
    """Download the official measured exit list once, not the requested IP.
    Missing IPv6 coverage and old/malformed feeds are never a negative match."""
    global _TOR_CACHE
    with _TOR_LOCK:
        if _TOR_CACHE and _TOR_CACHE[0]>time.monotonic():return _TOR_CACHE[1:]
        raw,status=_request_bytes('https://check.torproject.org/exit-addresses',{},
                                  headers={'Accept':'text/plain'},limit=2*1024*1024)
        now=datetime.now(timezone.utc);addresses={}
        if raw is not None:
            try:
                for line in raw.decode('ascii').splitlines():
                    if not line.startswith('ExitAddress '):continue
                    parts=line.split()
                    if len(parts)!=4:continue
                    target=public_ip(parts[1])
                    seen=datetime.fromisoformat(parts[2]+'T'+parts[3]).replace(tzinfo=timezone.utc)
                    if target and now-timedelta(hours=48)<=seen<=now+timedelta(minutes=10):
                        addresses[target]=max(seen,addresses.get(target,seen))
                if not addresses:status='invalid_response'
            except (ValueError,UnicodeError):status='invalid_response';addresses={}
        _TOR_CACHE=(time.monotonic()+(600 if status=='ok' else 30),status,addresses,now.isoformat())
        return _TOR_CACHE[1:]


def _tor_project(ip):
    status,addresses,checked_at=_tor_list()
    result=_empty('Tor Project',status)
    result['checked_at']=checked_at
    if status!='ok':return result
    # The list records observed exit addresses, not every Tor relay.
    supported=any(ipaddress.ip_address(a).version==ipaddress.ip_address(ip).version for a in addresses)
    result['detections']={'tor_exit':ip in addresses if supported else None}
    if ip in addresses:result['evidence']['last_seen']=addresses[ip].isoformat()
    if not supported:result['status']='partial'
    return result


def _cached(provider, ip, lookup, credential_fingerprint=None):
    # A bounded cache and concurrency cap protect provider quotas; holding the
    # lock only for cache bookkeeping avoids blocking other IPs during I/O.
    key = (provider, ip, credential_fingerprint)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] > time.monotonic():
            _CACHE.move_to_end(key)
            return hit[1]
        if key in _IN_FLIGHT or not _SLOTS.acquire(blocking=False):
            return _empty(provider, 'busy')
        _IN_FLIGHT.add(key)
    try:
        try:
            result = lookup(ip)
        except Exception:
            result = _empty(provider,'unavailable')
        ttl = 300 if result['status'] in ('ok', 'partial') else 30
        with _LOCK:
            _CACHE[key] = (time.monotonic() + ttl, result)
            _CACHE.move_to_end(key)
            while len(_CACHE) > 256:
                _CACHE.popitem(last=False)
        return result
    finally:
        with _LOCK:
            _IN_FLIGHT.discard(key)
            _SLOTS.release()


def lookup_ip(value, *, include_ipqs=True):
    ip = public_ip(value)
    if ip is None:
        return {'ip': None, 'status': 'unsupported_target', 'providers': []}
    # The historical datacenter action uses only ProxyCheck; no extra disclosure.
    specs=[('ProxyCheck.io',_proxycheck,'proxycheck')]
    if include_ipqs:
        specs += [('IPQualityScore',_ipqs,'ipqs'),
                  ('AbuseIPDB',_abuseipdb,'abuseipdb'),
                  ('IPinfo',_ipinfo,'ipinfo'),
                  ('IPLocation.net',_iplocation,'iplocation'),
                  ('RIPEstat',_ripestat,None),('Tor Project',_tor_project,None)]
    snapshot = credentials()
    def run(spec):
        name,fn,slug=spec
        if not slug:return _cached(name,ip,fn)
        key, state = snapshot[slug]
        if state == 'unavailable':return _empty(name,'key_unavailable')
        if not key and slug != 'proxycheck':return _empty(name,'not_configured')
        fingerprint = hashlib.sha256(key.encode()).digest()
        def lookup(target):
            result=fn(target,key=key)
            # Provider text is untrusted; never let an echoed key appear in a report.
            if key:
                def scrub(value):
                    if isinstance(value,str):
                        return value.replace(key,'[REDACTED]') if len(key)>=8 else ('[REDACTED]' if value==key else value)
                    if isinstance(value,dict):return {k:scrub(v) for k,v in value.items()}
                    if isinstance(value,list):return [scrub(v) for v in value]
                    return value
                for field in ('network','operator','evidence'):
                    result[field]=scrub(result.get(field))
            return result
        return _cached(name,ip,lookup,fingerprint)
    if len(specs)==1:providers=[run(specs[0])]
    else:
        # Per-report workers are capped by the same global network semaphore.
        with ThreadPoolExecutor(max_workers=4,thread_name_prefix='ip-intel') as pool:
            providers=list(pool.map(run,specs))
    report={'ip':ip,'status':'ok' if any(r['status'] in ('ok','partial') for r in providers) else 'unknown',
            'providers':providers}
    report['analysis']=analyse(report)
    return report


_STATUS = {'ok':'داده دریافت شد', 'partial':'داده ناقص', 'quota':'سهمیه پایان یافته',
           'denied':'دسترسی رد شد', 'unavailable':'سرویس در دسترس نیست',
           'busy':'سرویس مشغول است', 'invalid_response':'پاسخ نامعتبر',
           'not_configured':'کلید تنظیم نشده','key_unavailable':'مخزن کلیدها در دسترس نیست'}
_FLAG_LABELS = {'proxy':'Proxy', 'vpn':'VPN', 'tor':'Tor (تشخیص سرویس)', 'hosting':'دیتاسنتر',
                'anonymous':'ناشناس‌ساز', 'compromised':'آلوده گزارش‌شده', 'scraper':'Scraper',
                'active_vpn':'VPN فعال', 'active_tor':'Tor فعال', 'recent_abuse':'سوءاستفاده اخیر',
                'bot_status':'ربات', 'relay':'Relay','res_proxy':'پراکسی خانگی',
                'tor_exit':'خروجی مشاهده‌شده Tor','frequent_abuser':'سوءاستفاده مکرر',
                'high_risk_attacks':'حملات پرریسک','security_scanner':'اسکن امنیتی'}
_PRIMARY_FLAGS=('vpn','proxy','tor','tor_exit','hosting','anonymous','relay','res_proxy',
                'compromised','recent_abuse','frequent_abuser','high_risk_attacks','scraper','bot_status','active_vpn','active_tor','security_scanner')
_SCORE_META={'ProxyCheck.io':('risk_score','ریسک منبع'), 'IPQualityScore':('fraud_score','امتیاز تقلب IPQS'),
             'AbuseIPDB':('abuse_score','اطمینان سوءاستفاده'),
             'IPLocation.net':('fraud_score','امتیاز تقلب IP2Location')}
_LEVELS={'unknown':'نامشخص','low':'پایین','medium':'متوسط','high':'بالا','very_high':'بسیار بالا'}
_ICONS={'unknown':'⚪','low':'🟢','medium':'🟡','high':'🟠','very_high':'🔴'}
_ORDER=['unknown','low','medium','high','very_high']


def _level(provider,value):
    if value is None:return 'unknown'
    if provider in ('ProxyCheck.io','IPLocation.net'):
        return 'very_high' if value>=76 else 'high' if value>=51 else 'medium' if value>=26 else 'low'
    if provider=='IPQualityScore':
        return 'very_high' if value>=90 else 'high' if value>=75 else 'low'
    # AbuseIPDB confidence is not a fraud probability. These are local display bands.
    return 'very_high' if value>=90 else 'high' if value>=75 else 'medium' if value>0 else 'low'


def analyse(report):
    rows=report.get('providers',[])
    usable=[r for r in rows if r.get('status') in ('ok','partial')]
    scores=[]
    for row in usable:
        meta=_SCORE_META.get(row['provider'])
        if meta and _score(row.get(meta[0])) is not None:
            v=row[meta[0]];level=_level(row['provider'],v)
            band='زیر آستانه مشکوک IPQS' if row['provider']=='IPQualityScore' and v<75 else _LEVELS[level]
            if row['provider']=='IPLocation.net':band+=' (رده محلی رادار)'
            scores.append({'provider':row['provider'],'label':meta[1],'value':v,'level':level,'band':band})
    peak=max(scores,key=lambda x:_ORDER.index(x['level']),default=None)
    signals=[]
    for flag in _PRIMARY_FLAGS:
        positive=[r['provider'] for r in usable if r.get('detections',{}).get(flag) is True]
        negative=[r['provider'] for r in usable if r.get('detections',{}).get(flag) is False]
        state='conflict' if positive and negative else 'detected' if positive else 'not_detected' if negative else 'unknown'
        signals.append({'key':flag,'label':_FLAG_LABELS[flag],'state':state,'positive':positive,'negative':negative})
    by_key={r['key']:r for r in signals}
    sources={r['provider']:r for r in usable}
    network={}
    # Keep individual source data in the cards; don't present a mixed identity as one provider.
    for row in usable:
        if any(v for v in row.get('network',{}).values()):
            network={'source':row['provider'],**{k:v for k,v in row['network'].items() if v}}
            break
    operators=[{'provider':r['provider'],'name':r['operator']} for r in usable if r.get('operator')]
    insights=[]
    proxy=sources.get('ProxyCheck.io',{})
    if proxy.get('risk_score')==33 and proxy.get('detections',{}).get('hosting') is True:
        insights.append('ریسک ۳۳ با امتیاز پایه Hosting در ProxyCheck سازگار است؛ به‌تنهایی نشانه کلاهبرداری نیست.')
    elif by_key['hosting']['positive']:
        insights.append('IP به عنوان میزبانی/دیتاسنتر گزارش شده؛ این نوع شبکه به‌تنهایی دلیل سوءاستفاده نیست.')
    for flag,label in [('vpn','VPN'),('proxy','Proxy'),('tor','Tor'),('res_proxy','پراکسی خانگی')]:
        signal=by_key[flag]
        if signal['state']=='conflict':
            insights.append(f'تشخیص {label} میان منابع متفاوت است: '+', '.join(signal['positive'])+' گزارش مثبت؛ '+', '.join(signal['negative'])+' گزارش منفی.')
        elif signal['state']=='detected':
            insights.append(f'{label} توسط '+', '.join(signal['positive'])+' گزارش شده است.')
    if by_key['tor_exit']['positive']:
        insights.append('این IP در فهرست خروجی‌های مشاهده‌شده Tor Project وجود دارد؛ این به معنی اثبات سوءاستفاده نیست.')
    ipqs=sources.get('IPQualityScore',{})
    fraud=ipqs.get('fraud_score')
    if fraud is not None and fraud>=75:
        insights.append(f'امتیاز IPQS برابر {fraud} است؛ '+('به آستانه پرریسک منبع رسیده' if fraud>=90 else 'از آستانه مشکوک منبع گذشته')+'، اما احتمال قطعی کلاهبرداری نیست.')
    loc=sources.get('IPLocation.net',{})
    if loc.get('fraud_score') is not None:
        insights.append(f"IPLocation.net امتیاز تقلب {loc['fraud_score']} از ۱۰۰ را گزارش کرده؛ رده آن در رادار محلی است و با امتیاز سایر منابع یکسان نیست.")
    abuse=sources.get('AbuseIPDB',{}).get('evidence',{})
    if abuse.get('total_reports') is not None:
        insights.append(f"AbuseIPDB: {abuse['total_reports']} گزارش در ۹۰ روز اخیر؛ گزارش‌ها لزوماً اثبات جرم نیستند.")
    if any(by_key[k]['positive'] for k in ('compromised','recent_abuse','frequent_abuser','high_risk_attacks')):
        insights.append('حداقل یک منبع سیگنال سوءاستفاده/آلودگی گزارش کرده است؛ جزئیات منبع را بررسی کنید.')
    if all(by_key[k]['state']=='not_detected' for k in ('vpn','proxy','tor')):
        insights.append('منابع پاسخ‌دهنده VPN، Proxy یا Tor را گزارش نکرده‌اند؛ این نتیجه محدود به پوشش و زمان مشاهده آن منابع است.')
    reputation=[r for r in usable if r['provider']!='RIPEstat' and r['provider']!='Tor Project']
    if not scores:insights.append('هیچ امتیاز ریسک یا تقلب معتبر دریافت نشده؛ درباره کیفیت IP نمی‌توان نتیجه عددی گرفت.')
    elif len(scores)==1:insights.append('فقط یک منبع امتیاز داده است؛ برای ارزیابی مستقل، کلید منابع دیگر را تنظیم کنید.')
    if any(row.get('status')=='key_unavailable' for row in rows):
        insights.append('مخزن رمزگذاری‌شده کلیدهای API در دسترس نیست؛ مدیر باید وضعیت آن را بررسی کند.')
    if sum(row.get('status')=='not_configured' for row in rows):
        insights.append('برخی منابع به دلیل نبود کلید API بررسی نشده‌اند.')
    return {'level':peak['level'] if peak else 'unknown','label':_LEVELS[peak['level']] if peak else 'نامشخص',
            'peak':peak,'scores':scores,'signals':signals,'network':network,'operators':operators,'insights':insights,
            'coverage':{'received':len(usable),'total':len(rows),'reputation':len(reputation),'scored':len(scores),
                        'configured':sum(r.get('status') not in ('not_configured','key_unavailable') for r in rows)},
            'disclaimer':'امتیازها مستقل‌اند و میانگین یا احتمال کلاهبرداری نیستند. عدم تشخیص، ضمانت پاکی IP نیست؛ وضعیت محتوای ترافیک یا فعال بودن VPN روی سرور از این داده‌ها اثبات نمی‌شود.'}


def _bar(value):
    n=min(10,max(0,int(value/10+0.5)))
    return '▰'*n+'▱'*(10-n)


def _date(value):
    try:
        dt=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if dt.tzinfo is None:return _safe(value) or 'نامشخص'
        return dt.astimezone(timezone.utc).strftime('%Y-%m-%d · %H:%M UTC')
    except (ValueError,TypeError):return 'نامشخص'


_PARSABR_WINDOW=[]
_PARSABR_BACKOFF=0.0


def _parsabr(asn):
    """Only query a single origin ASN. Graph edges describe the AS, not an IP route."""
    global _PARSABR_BACKOFF
    now=time.monotonic()
    with _LOCK:
        _PARSABR_WINDOW[:]=[t for t in _PARSABR_WINDOW if t>now-60]
        if now<_PARSABR_BACKOFF or len(_PARSABR_WINDOW)>=60:
            return {'status':'quota'}
        _PARSABR_WINDOW.append(now)
    raw,status=_request('https://bgp.parsabr.com/api/v1/asns/'+asn[2:],{})
    if status=='quota':
        with _LOCK:
            _PARSABR_BACKOFF=time.monotonic()+60
    if raw is None:
        return {'status':status}
    graph=_dict(raw.get('graph'))
    nodes,edges=graph.get('nodes'),graph.get('edges')
    if not isinstance(nodes,list) or not isinstance(edges,list):
        return {'status':'invalid_response'}
    focus=[n for n in nodes if isinstance(n,dict) and n.get('focus') is True]
    if len(focus)!=1 or focus[0].get('id')!=asn or str(focus[0].get('asn'))!=asn[2:]:
        return {'status':'invalid_response'}
    adjacent=[]
    for edge in edges:
        if not isinstance(edge,dict) or edge.get('to')!=asn:
            continue
        source=edge.get('from')
        if _public_as_label(source) and source!=asn and source not in adjacent:
            adjacent.append(source)
        if len(adjacent)==5:
            break
    return {'status':'ok','asn':asn,'name':_safe(focus[0].get('name')),
            'country':_safe(focus[0].get('cc')),'incoming':adjacent,
            'timestamp':_date(raw.get('data_timestamp'))}


def _public_as_label(value):
    if not isinstance(value,str) or not value.startswith('AS') or not 3<=len(value)<=12:
        return False
    digits=value[2:]
    if not digits.isascii() or not digits.isdigit() or digits.startswith('0'):
        return False
    n=int(digits)
    return 0<n<4294967295 and not (64496<=n<=65551 or n>=4200000000 or n==23456)


_RPKI_STATUS={'valid':'مجاز طبق ROA','invalid_asn':'شماره AS مجاز نیست',
              'invalid_length':'طول پیشوند مجاز نیست','unknown':'ROA پیدا نشد'}


def _prefix_info(key):
    prefix,asn=key
    network=ipaddress.ip_network(prefix)
    result={'status':'unavailable','prefix':prefix,'asn':asn}
    base='https://stat.ripe.net/data/'
    raw,_=_request(base+'rpki-validation/data.json',{'resource':asn[2:],'prefix':prefix})
    data=_dict(_dict(raw).get('data'))
    state=data.get('status')
    if (_dict(raw).get('status')=='ok' and data.get('prefix')==prefix
            and str(data.get('resource')) in (asn,asn[2:]) and isinstance(state,str) and state in _RPKI_STATUS):
        result.update(rpki=state,rpki_label=_RPKI_STATUS[state],status='partial')
    raw,_=_request(base+'routing-status/data.json',{'resource':prefix})
    data=_dict(_dict(raw).get('data'))
    if _dict(raw).get('status')=='ok' and data.get('resource')==prefix:
        family=_dict(_dict(data.get('visibility')).get('v'+str(network.version)))
        seen,total=family.get('ris_peers_seeing'),family.get('total_ris_peers')
        if type(seen) is int and type(total) is int and 0<=seen<=total and total>0:
            result.update(seen=seen,total=total,percent=round(seen*100/total,1),
                          status='ok' if 'rpki' in result else 'partial')
            if isinstance(data.get('query_time'),str):
                result['at']=_date(data['query_time'])
    return result


def _prefix_lines(data):
    lines=[f"🛣 RIPEstat · {data['prefix']} · {data['asn']}",
           'مجوز اعلان مسیر (RPKI): '+data.get('rpki_label','نامشخص')]
    if 'seen' in data:
        lines.append(f"دیدپذیری در RIS: {data['seen']} از {data['total']} همتا ({data['percent']:g}%)")
        if data.get('at'):lines.append('زمان مشاهده: '+data['at'])
    return lines


def lookup_routed_ip(value):
    report=lookup_ip(value)
    ripe=next((r for r in report['providers'] if r['provider']=='RIPEstat' and r['status']=='ok'),None)
    if ripe and _public_as_label(ripe['network'].get('asn')):
        asn=ripe['network']['asn']
        prefix=ripe['network'].get('range')
        if public_ip(value) and prefix:
            with ThreadPoolExecutor(max_workers=2) as pool:
                future=pool.submit(_cached,'RIPE-prefix',(prefix,asn),_prefix_info)
                data=_cached('ParsAbr',asn,_parsabr)
                info=future.result()
                if info.get('prefix'):
                    report['prefix_info']=info
        else:
            data=_cached('ParsAbr',asn,_parsabr)
        report['parsabr']={k:data[k] for k in ('status','asn','name','country','incoming','timestamp') if k in data}
    return report


def _parsabr_lines(data):
    if data.get('status')!='ok':
        return ['پارس‌ابر · '+_STATUS.get(data.get('status'),'نامشخص')]
    lines=[f"🛰 پارس‌ابر | {data['asn']} · {data.get('name') or 'نامشخص'}",
           'زمان داده BGP: '+data['timestamp']]
    if data['incoming']:
        lines.append('نمونه همسایه‌های ورودی AS: '+', '.join(data['incoming']))
    lines.append('گراف کل شبکه است و دسترسی لحظه‌ای سرور را نشان نمی‌دهد.')
    return lines


def format_reputation(report):
    if report['status'] == 'unsupported_target':
        return 'فقط IP عمومی معتبر (IPv4/IPv6) قابل استعلام است.'
    a=report.get('analysis') or analyse(report)
    c=a['coverage']
    lines=[ '🛡 SONAR RADAR | تحلیل اعتبار IP', '━━━━━━━━━━━━━━━━━━━━',
            f"🌐 {report['ip']}", f"{_ICONS[a['level']]} بالاترین رده امتیاز منابع: {a['label']}",
            f"📊 پوشش: {c['received']} از {c['total']} منبع · {c['scored']} امتیاز مستقل"]
    if a['peak']:lines.append(f"منبع هشدار: {a['peak']['provider']}")
    lines+=['','📈 ارزیابی عددی منابع']
    if not a['scores']:lines.append('⚪ امتیاز قابل استناد دریافت نشد.')
    for item in a['scores']:
        lines.append(f"{_ICONS[item['level']]} {item['provider']} · {item['label']}\n   {_bar(item['value'])}  {item['value']} / 100 · {item['band']}")
    network=a['network']
    if network:
        lines+=['','🌍 هویت شبکه · '+network['source']]
        for key,label in [('type','نوع IP'),('provider','مالک/ارائه‌دهنده'),('asn','ASN'),('range','بازه شبکه'),('country_name','کشور'),('country_code','کد کشور'),('city_name','شهر')]:
            if network.get(key):lines.append(f"• {label}: {network[key]}")
    routing=next((r['network'] for r in report['providers'] if r['provider']=='RIPEstat' and r.get('network')),None)
    if routing and network.get('source')!='RIPEstat':
        lines.append(f"• مسیر BGP (RIPEstat): {routing.get('asn') or 'نامشخص'} · {routing.get('range') or 'نامشخص'}")
    if report.get('prefix_info'):
        lines.extend(_prefix_lines(report['prefix_info']))
    if report.get('parsabr'):
        lines.extend(_parsabr_lines(report['parsabr']))
    lines+=['','🔎 تشخیص اتصال و سابقه']
    for sig in a['signals']:
        if sig['key'] not in ('vpn','proxy','tor','tor_exit','hosting','anonymous','compromised','recent_abuse') and sig['state']=='unknown':continue
        state=sig['state'];yes=sig['positive'];no=sig['negative']
        if state=='conflict':desc='⚠️ اختلاف · + '+', '.join(yes)+' | − '+', '.join(no)
        elif state=='detected':desc='🟠 گزارش شده · '+', '.join(yes)
        elif state=='not_detected':desc='⚪ گزارش نشده · '+', '.join(no)
        else:desc='◌ نامشخص'
        lines.append(f"{sig['label']}: {desc}")
    if a['operators']:
        lines+=['','🏷 نام سرویس گزارش‌شده']+[f"• {r['name']} · {r['provider']}" for r in a['operators']]
    lines+=['','🧠 جمع‌بندی تحلیلی']+[f"• {v}" for v in a['insights']]
    lines+=['','📡 منابع و زمان استعلام (UTC)']
    for row in report['providers']:
        lines.append(f"{'✓' if row['status'] in ('ok','partial') else '—'} {row['provider']} · {_STATUS.get(row['status'],'نامشخص')}")
        if row['status'] in ('ok','partial'):
            lines.append('   '+_date(row['checked_at']))
        if row.get('confidence') is not None:lines.append(f"   اطمینان تشخیص: {row['confidence']} / 100")
        ev=row.get('evidence',{})
        if ev.get('distinct_reporters') is not None:lines.append(f"   گزارش‌دهندگان مستقل: {ev['distinct_reporters']}")
        if ev.get('last_reported_at'):lines.append(f"   آخرین گزارش: {_date(ev['last_reported_at'])}")
        if ev.get('last_seen'):lines.append(f"   آخرین مشاهده: {_date(ev['last_seen'])}")
        if ev.get('proxy_type'):lines.append(f"   نوع اتصال گزارش‌شده: {ev['proxy_type']}")
        if ev.get('threat'):lines.append(f"   تهدید گزارش‌شده: {ev['threat']}")
        if ev.get('last_seen_days') is not None:lines.append(f"   آخرین مشاهده (روز قبل): {ev['last_seen_days']}")
        if ev.get('attack_count') is not None:lines.append(f"   رخدادهای ثبت‌شده: {ev['attack_count']}")
    lines+=['','ⓘ '+a['disclaimer']]
    return '\n'.join(lines)
