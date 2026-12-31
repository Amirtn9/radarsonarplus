"""Best-effort Telegram callback acknowledgement helpers."""
from __future__ import annotations
import asyncio
import logging
try:
    from telegram.error import BadRequest, NetworkError
except Exception:  # Source-only tests may load handlers without Telegram installed.
    class BadRequest(Exception):
        pass
    class NetworkError(Exception):
        pass

logger = logging.getLogger(__name__)

# Never report raw Bot API descriptions: they may contain supplied text,
# links, credentials or arbitrary server response fragments. These stable
# categories are deliberately allowlisted and safe for logs/admin alerts.
def bad_request_code(error):
    message = str(error).lower().replace('’', "'")
    categories = (
        ('query_expired', ('query is too old', 'query id is invalid', 'query is not found', 'response timeout expired', 'query too old')),
        ('not_modified', ('message is not modified',)),
        ('custom_emoji', ('custom emoji', 'custom_emoji', 'emoji_not_allowed', 'emoji document', 'premium')),
        ('entity_format', ("can't parse entities", 'cannot parse entities', 'entity_bounds_invalid', 'entity bounds invalid',
                           'entity offset', 'entity length', 'invalid entity', 'unsupported start tag', "can't find end of",
                           'wrong entity', 'entity_text_invalid', 'entities_too_long', 'too many entities')),
        ('keyboard_format', ('button_type_invalid', 'button_text_invalid', 'button_data_invalid', 'inline keyboard expected',
                             'invalid inline keyboard', 'button_user_invalid', 'button icon', 'reply markup is invalid')),
        ('message_too_long', ('message is too long','message text is too long','message_too_long','caption is too long')),
        ('empty_message', ('message text is empty','message must be non-empty','message_empty')),
        ('reply_missing', ('message to be replied not found','message to reply not found','reply message not found','reply_message_not_found')),
        ('edit_unavailable', ('message to edit not found',"message can't be edited",'message cannot be edited','message_id_invalid')),
        ('thread_missing', ('message thread not found','topic_closed','topic closed','topic_deleted')),
        ('chat_unavailable', ('chat not found','chat_write_forbidden','not enough rights','bot is not a member','chat was deleted')),
    )
    for code, patterns in categories:
        if any(pattern in message for pattern in patterns):return code
    return 'bad_request_unknown'


FORMATTING_REJECTIONS=frozenset(('custom_emoji','entity_format','keyboard_format'))
EXPECTED_DELIVERY_REJECTIONS=frozenset(('query_expired','not_modified','reply_missing','edit_unavailable','thread_missing','chat_unavailable'))


async def safe_callback_answer(query, *args, **kwargs):
    """Acknowledge callback queries without letting expired IDs abort actions.

    Telegram callback query IDs have a short validity window. A stale callback
    acknowledgement is a UI race; the action handler should still finish safely.
    """
    if query is None:
        return False
    try:
        await query.answer(*args, **kwargs)
        return True
    except BadRequest as exc:
        if bad_request_code(exc)=='query_expired':
            logger.debug('Ignoring expired Telegram callback acknowledgement')
        else:
            logger.warning('Telegram callback acknowledgement rejected: %s', type(exc).__name__)
        return False
    except (NetworkError, asyncio.TimeoutError, TimeoutError) as exc:
        logger.debug('Telegram callback acknowledgement transport failure: %s', type(exc).__name__)
        return False
    except Exception as exc:
        logger.debug('Telegram callback acknowledgement failed: %s', type(exc).__name__)
        return False
