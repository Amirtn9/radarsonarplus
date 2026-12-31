"""Public-IP intelligence; provider opinions, never proof of abuse.

Only explicit reputation/datacenter actions call these services. No credentials,
SSH material, or user information are sent. Results are short-lived in memory.
"""
from __future__ import annotations

import ipaddress
import math
import os
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from urllib.parse import quote

import requests

_CACHE = OrderedDict()
_LOCK = threading.RLock()
_IN_FLIGHT = set()
_SLOTS = threading.BoundedSemaphore(4)
_FLAGS = ('proxy', 'vpn', 'tor', 'hosting', 'anonymous', 'compromised', 'scraper')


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
        return ' '.join(str(value).split())[:160] or None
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
            'checked_at': datetime.now(timezone.utc).isoformat(),
            'risk_score': None, 'fraud_score': None, 'confidence': None,
            'network': {}, 'detections': {}, 'operator': None}


def _request(url, params):
    try:
        with requests.get(url, params=params, headers={'Accept': 'application/json'},
                          timeout=(3, 5), allow_redirects=False, stream=True) as response:
            if response.status_code == 429:
                return None, 'quota'
            if response.status_code in (401, 403):
                return None, 'denied'
            if response.status_code != 200:
                return None, 'unavailable'
            import json
            data = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                data.extend(chunk)
                if len(data) > 262144:
                    return None, 'invalid_response'
            payload = json.loads(data)
            return (payload, 'ok') if isinstance(payload, dict) else (None, 'invalid_response')
    except (requests.RequestException, ValueError, TypeError):
        return None, 'unavailable'


def _proxycheck(ip):
    result = _empty('ProxyCheck.io', 'unavailable')
    params = {'tag': '0'}
    key = os.getenv('SONAR_PROXYCHECK_API_KEY', '').strip()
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
    if result['risk_score'] is None and not any(v is not None for v in result['detections'].values()):
        result['status'] = 'partial'
    return result


def _ipqs(ip):
    key = os.getenv('SONAR_IPQS_API_KEY', '').strip()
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
                  detections={k: _flag(raw.get(k)) for k in ('proxy','vpn','tor','active_vpn','active_tor','recent_abuse','bot_status')},
                  network={'provider': _safe(raw.get('ISP')), 'asn': _safe(raw.get('ASN')),
                           'type': _safe(raw.get('connection_type')), 'country_code': _safe(raw.get('country_code')),
                           'city_name': _safe(raw.get('city'))})
    if result['fraud_score'] is None:
        result['status'] = 'partial'
    return result


def _cached(provider, ip, lookup):
    # A bounded cache and concurrency cap protect provider quotas; holding the
    # lock only for cache bookkeeping avoids blocking other IPs during I/O.
    key = (provider, ip)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] > time.monotonic():
            _CACHE.move_to_end(key)
            return hit[1]
        if key in _IN_FLIGHT or not _SLOTS.acquire(blocking=False):
            return _empty(provider, 'busy')
        _IN_FLIGHT.add(key)
    try:
        result = lookup(ip)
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
    providers = [_cached('ProxyCheck.io', ip, _proxycheck)]
    if include_ipqs and os.getenv('SONAR_IPQS_API_KEY', '').strip():
        providers.append(_cached('IPQualityScore', ip, _ipqs))
    return {'ip': ip, 'status': 'ok' if any(r['status'] in ('ok', 'partial') for r in providers) else 'unknown',
            'providers': providers}


_STATUS = {'ok':'داده دریافت شد', 'partial':'داده ناقص', 'quota':'سهمیه پایان یافته',
           'denied':'دسترسی رد شد', 'unavailable':'سرویس در دسترس نیست',
           'busy':'سرویس مشغول است', 'invalid_response':'پاسخ نامعتبر',
           'not_configured':'کلید تنظیم نشده'}
_FLAG_LABELS = {'proxy':'Proxy', 'vpn':'VPN', 'tor':'Tor', 'hosting':'Hosting',
                'anonymous':'ناشناس‌ساز', 'compromised':'آلوده گزارش‌شده', 'scraper':'Scraper',
                'active_vpn':'VPN فعال', 'active_tor':'Tor فعال', 'recent_abuse':'سوءاستفاده اخیر', 'bot_status':'Bot'}


def format_reputation(report):
    if report['status'] == 'unsupported_target':
        return 'فقط IP عمومی معتبر (IPv4/IPv6) قابل استعلام است.'
    lines = [f"🛡 اعتبار IP: {report['ip']}"]
    for row in report['providers']:
        lines += ['', f"{row['provider']} — {_STATUS.get(row['status'], 'نامشخص')}", f"زمان استعلام: {row['checked_at']}"]
        score = row['risk_score'] if row['provider']=='ProxyCheck.io' else row['fraud_score']
        label = 'ریسک' if row['provider']=='ProxyCheck.io' else 'امتیاز تقلب'
        lines.append(f"{label}: {str(score)+' / 100' if score is not None else 'نامشخص'}")
        if score is not None:
            if row['provider']=='ProxyCheck.io':
                band='زیاد' if score>=76 else 'بالا رفته' if score>=51 else 'متوسط' if score>=26 else 'پایین'
            else:
                band='پرریسک' if score>=90 else 'مشکوک' if score>=75 else 'زیر آستانه مشکوک'
            lines.append(f'رده ریسک: {band}')
        if row['confidence'] is not None:
            lines.append(f"اطمینان تشخیص: {row['confidence']} / 100")
        network = row['network']
        for field, title in [('type','نوع شبکه'),('provider','ارائه‌دهنده'),('asn','ASN'),('country_name','کشور'),('country_code','کد کشور'),('city_name','شهر')]:
            if network.get(field):
                lines.append(f"{title}: {network[field]}")
        for flag, value in row['detections'].items():
            lines.append(f"{_FLAG_LABELS.get(flag, flag)}: {('بله' if value else 'خیر') if value is not None else 'نامشخص'}")
        lines.append(f"نام سرویس/اپراتور: {row['operator'] or 'نامشخص'}")
    lines += ['', 'امتیاز و تشخیص‌ها نظر سرویس هستند؛ اثبات کلاهبرداری یا تضمین تمیزی IP نیستند. نام Psiphon یا هر VPN فقط در صورت گزارش واقعی منبع نمایش داده می‌شود.']
    return '\n'.join(lines)
