"""Plain-text report rendering; missing and stale telemetry stay unknown."""
from datetime import datetime, timezone
import logging
from telegram_safety import BadRequest, NetworkError, bad_request_code, FORMATTING_REJECTIONS

log=logging.getLogger(__name__)

FRESH_SECONDS = 300


def chunks(text, limit=3800):
    """Bound each Telegram message in UTF-16 units, ideally at a newline."""
    part, units = [], 0
    for line in str(text).splitlines(keepends=True):
        length = len(line.encode('utf-16-le')) // 2
        if part and units + length > limit:
            yield ''.join(part)
            part, units = [], 0
        for char in line:
            size = 2 if ord(char)>0xffff else 1
            if units+size > limit:
                yield ''.join(part)
                part, units = [], 0
            part.append(char)
            units += size
    if part:
        yield ''.join(part)


async def reply_plain(message, text, *, operation='server_action'):
    """No automatic quote: a deleted/stale original message cannot break delivery."""
    try:
        return await message.reply_text(str(text),parse_mode=None,do_quote=False)
    except BadRequest as exc:
        log.warning('Telegram report reply rejected; operation=%s reason=%s',operation,bad_request_code(exc))
    except NetworkError as exc:
        log.warning('Telegram report reply unconfirmed; operation=%s type=%s',operation,type(exc).__name__)
    return None


async def edit_plain_status(message, text, *, operation='server_action', reply_markup=None):
    """Edit only an existing status; delivery failures are not job failures."""
    for attempt in range(2):
        try:
            await message.edit_text(text,parse_mode=None,reply_markup=reply_markup)
            return True
        except BadRequest as exc:
            code=bad_request_code(exc)
            if code=='not_modified':return True
            log.warning('Telegram status edit rejected; operation=%s reason=%s',operation,code)
            return False
        except NetworkError:
            if attempt:
                log.warning('Telegram status edit unconfirmed; operation=%s',operation)
                return False
    return False


async def deliver_plain_report(message, report, *, progress=None, operation='server_action'):
    """Deliver bounded plain-text pages; never blindly resend an uncertain page.

    Prefer editing the known progress message. A definitive rejection of that
    edit permits sending a new page, but a timeout may already have delivered
    the edit; retry the same edit once and stop if it remains uncertain.
    """
    pages=[page for page in chunks(report) if page.strip()]
    if not pages:pages=['خروجی قابل نمایش نیست.']
    delivered=0
    if progress is not None:
        uncertain=False
        for attempt in range(2):
            try:
                await progress.edit_text(pages[0],parse_mode=None)
                delivered=1
                break
            except BadRequest as exc:
                code=bad_request_code(exc)
                if code=='not_modified':
                    delivered=1
                    break
                log.warning('Telegram report edit rejected; operation=%s reason=%s',operation,code)
                if uncertain or code not in (FORMATTING_REJECTIONS|{'edit_unavailable','message_too_long','empty_message','bad_request_unknown'}):
                    return False
                # Definitive failed edit, before any page was delivered.
                break
            except NetworkError as exc:
                uncertain=True
                if attempt:
                    log.warning('Telegram report edit unconfirmed; operation=%s type=%s',operation,type(exc).__name__)
                    return False
    for page in pages[delivered:]:
        sent=await reply_plain(message,page,operation=operation)
        if sent is None:
            log.warning('Telegram report incomplete; operation=%s delivered=%s total=%s',operation,delivered,len(pages))
            return False
        delivered+=1
    return True


def fresh_status(row, now=None):
    now = now or datetime.now(timezone.utc)
    value = row.get('last_checked_at')
    try:
        if isinstance(value,str):
            value = datetime.fromisoformat(value.replace('Z','+00:00'))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        age = (now-value).total_seconds()
        if not 0 <= age <= FRESH_SECONDS:
            return 'Unknown'
    except (AttributeError,TypeError,ValueError):
        return 'Unknown'
    status = str(row.get('last_status') or '').strip().lower()
    return {'online':'Online','offline':'Offline'}.get(status,'Unknown')



def checkhost_summary(sample,now):
    if not sample:
        return 'پایش دوره‌ای غیرفعال'
    measured=sample.get('measured')
    if not measured:
        return 'در انتظار نمونه'
    age=(now-measured).total_seconds()
    if age<0 or age>1200:
        return 'نمونه تازه موجود نیست'
    lines=sample.get('results') or []
    details=('\n'+'\n'.join(lines)) if lines else ''
    loss=sample.get('loss')
    if type(loss) not in (float,int) or not 0<=loss<=100:
        return 'نتیجه نامشخص'+details
    label='بدون اختلال مشهود' if loss<=10 else 'اختلال محتمل' if loss>=25 else 'افت جزئی'
    return f'{label} · بی‌پاسخی {loss:g}٪ · {int(age//60)} دقیقه قبل'+details
