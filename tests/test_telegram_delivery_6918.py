"""Delivery regressions using a mock Telegram transport, no real user or server."""
import ast
import asyncio
import hashlib
import html
from html.parser import HTMLParser
from dataclasses import dataclass
import logging
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from report_delivery import deliver_plain_report, edit_plain_status, chunks
from telegram_safety import BadRequest, NetworkError, bad_request_code, FORMATTING_REJECTIONS
from runtime import background_callback

ROOT=Path(__file__).resolve().parents[1]

class Reports(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message=SimpleNamespace(reply_text=AsyncMock(return_value=object()))
        self.progress=SimpleNamespace(edit_text=AsyncMock(return_value=object()))

    async def test_utf16_reports_keep_plain_text_and_never_quote(self):
        body='نام [سرور] _test_ <tag>\n'+'😀'*4200+'\nپایان'
        pages=list(chunks(body))
        self.assertEqual(''.join(pages),body)
        self.assertTrue(all(len(p.encode('utf-16-le'))//2<=3800 for p in pages))
        self.assertTrue(await deliver_plain_report(self.message,body,progress=self.progress))
        self.progress.edit_text.assert_awaited_once_with(pages[0],parse_mode=None)
        sent=self.message.reply_text.await_args_list
        self.assertEqual([call.args[0] for call in sent],pages[1:])
        self.assertTrue(all(call.kwargs=={'parse_mode':None,'do_quote':False} for call in sent))

    async def test_definitive_rejected_edit_falls_back_without_quote(self):
        self.progress.edit_text.side_effect=BadRequest('Message to edit not found')
        self.assertTrue(await deliver_plain_report(self.message,'گزارش',progress=self.progress))
        self.message.reply_text.assert_awaited_once_with('گزارش',parse_mode=None,do_quote=False)

    async def test_uncertain_edit_retries_only_same_message(self):
        self.progress.edit_text.side_effect=NetworkError('uncertain')
        self.assertFalse(await deliver_plain_report(self.message,'گزارش',progress=self.progress))
        self.assertEqual(self.progress.edit_text.await_count,2)
        self.message.reply_text.assert_not_awaited()

    async def test_not_modified_after_timeout_confirms_delivery(self):
        self.progress.edit_text.side_effect=[NetworkError('uncertain'),BadRequest('Message is not modified')]
        self.assertTrue(await deliver_plain_report(self.message,'گزارش',progress=self.progress))
        self.message.reply_text.assert_not_awaited()

    async def test_unknown_send_rejection_does_not_replay(self):
        self.message.reply_text.side_effect=BadRequest('unknown secret value')
        with self.assertLogs('report_delivery',level='WARNING') as log:
            self.assertFalse(await deliver_plain_report(self.message,'report'+'😀'*4200))
        self.assertEqual(self.message.reply_text.await_count,1)
        self.assertNotIn('secret value',' '.join(log.output))

    async def test_uncertain_send_is_not_replayed(self):
        self.message.reply_text.side_effect=NetworkError('uncertain')
        self.assertFalse(await deliver_plain_report(self.message,'😀'*4200))
        self.assertEqual(self.message.reply_text.await_count,1)

    async def test_blank_report_has_readable_placeholder(self):
        self.assertTrue(await deliver_plain_report(self.message,'\n '*5000))
        self.message.reply_text.assert_awaited_once_with('خروجی قابل نمایش نیست.',parse_mode=None,do_quote=False)

    async def test_chat_rejection_does_not_send_new_page(self):
        self.progress.edit_text.side_effect=BadRequest('Chat not found')
        self.assertFalse(await deliver_plain_report(self.message,'report',progress=self.progress))
        self.message.reply_text.assert_not_awaited()

    async def test_agent_status_rejected_is_not_a_job_exception(self):
        self.progress.edit_text.side_effect=BadRequest('ENTITY_BOUNDS_INVALID')
        self.assertFalse(await edit_plain_status(self.progress,'agent result',operation='agent_result'))
        self.assertEqual(self.progress.edit_text.await_count,1)

    async def test_agent_status_timeout_retries_half_open_edit_only(self):
        self.progress.edit_text.side_effect=[NetworkError('uncertain'),BadRequest('Message is not modified')]
        self.assertTrue(await edit_plain_status(self.progress,'agent result',operation='agent_result'))
        self.assertEqual(self.progress.edit_text.await_count,2)

    def test_safe_reason_classification(self):
        for raw,expected in [
            ('Bad Request: ENTITY_BOUNDS_INVALID','entity_format'),
            ('Bad Request: BUTTON_DATA_INVALID','keyboard_format'),
            ('Bad Request: message is too long','message_too_long'),
            ("Bad Request: message can't be edited",'edit_unavailable'),
            ('Bad Request: some confidential text','bad_request_unknown')]:
            self.assertEqual(bad_request_code(BadRequest(raw)),expected)

    async def test_background_error_context_keeps_original_update(self):
        update=object()
        app=SimpleNamespace(create_task=lambda coro,**kwargs: self.make_job(coro,kwargs))
        reached=[]
        async def operation(update,context):reached.append(update)
        await background_callback(operation)(update,SimpleNamespace(application=app))
        await self.task
        self.assertEqual(self.task_options,{'name':'operation','update':update})
        self.assertEqual(reached,[update])

    def make_job(self,coro,kwargs):
        self.task_options=kwargs
        self.task=asyncio.create_task(coro)
        return self.task


# Exercise the actual production decorator and _do_post method with an isolated
# fake transport even when the pinned PTB dependency isn't installed locally.
# The repository's separate test_bot_emoji.py covers the real PTB wire format.
class FakeBot:
    def __init__(self,*args,**kwargs):
        self.calls=[]
        self.errors=[]
    async def _do_post(self,endpoint,data,**kwargs):
        self.calls.append((endpoint,data.copy()))
        if self.errors:
            error=self.errors.pop(0)
            if error:raise error
        return {'ok':True}

def emoji_scope():
    parsed=ast.parse((ROOT/'bot_emoji.py').read_text())
    names={'_glyph','_utf16','_dict','EmojiTheme','decorate_keyboard','emoji_entities','_EmojiHTML',
           'decorate_payload','_emoji_denial','EmojiBot'}
    nodes=[n for n in parsed.body if getattr(n,'name',None) in names or
           (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('EMOJI','MESSAGE_ENDPOINTS') for t in n.targets))]
    scope=dict(globals(),ExtBot=FakeBot,TelegramError=Exception,log=logging.getLogger('emoji-test'))
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(ROOT/'bot_emoji.py'),'exec'),scope)
    return scope

class EmojiDelivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope=emoji_scope()
        self.theme=self.scope['EmojiTheme']('Synthetic',(('✅','123'),('🛰️','456')))
        self.bot=self.scope['EmojiBot']()
        self.bot.set_emoji_theme(self.theme)

    def test_unmatched_glyphs_stay_unicode_and_matched_utf16_is_exact(self):
        entities,changed=self.scope['emoji_entities']('😀 ✅',[],self.theme)
        self.assertTrue(changed)
        self.assertEqual(entities,[{'type':'custom_emoji','offset':3,'length':1,'custom_emoji_id':'123'}])
        decorated,changed,_=self.scope['decorate_payload']('sendMessage',{'text':'<b>😀 ✅</b>','parse_mode':'HTML'},self.theme)
        self.assertTrue(changed)
        self.assertEqual(decorated['text'],'<b>😀 <tg-emoji emoji-id="123">✅</tg-emoji></b>')

    async def test_entity_rejection_retries_original_payload_only_once(self):
        self.bot.errors=[BadRequest('ENTITY_BOUNDS_INVALID')]
        original={'chat_id':1,'text':'✅'}
        await self.bot._do_post('sendMessage',original)
        self.assertEqual(len(self.bot.calls),2)
        self.assertIn('entities',self.bot.calls[0][1])
        self.assertEqual(self.bot.calls[1][1],original)
        self.assertFalse(self.bot.emoji_blocked)

    async def test_timeout_does_not_duplicate(self):
        self.bot.errors=[NetworkError('uncertain')]
        with self.assertRaises(NetworkError):
            await self.bot._do_post('sendMessage',{'chat_id':1,'text':'✅'})
        self.assertEqual(len(self.bot.calls),1)

    async def test_unmodified_payload_is_not_retried(self):
        self.bot.errors=[BadRequest("Can't parse entities")]
        with self.assertRaises(BadRequest):
            await self.bot._do_post('sendMessage',{'chat_id':1,'text':'😀'})
        self.assertEqual(len(self.bot.calls),1)
