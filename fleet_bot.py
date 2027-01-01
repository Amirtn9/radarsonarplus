"""Multi-select wizard for approved Iran/foreign relay Agents and admin-owned installs.
Does not replace the original single-node installer or WebSocket protocol.
"""
from __future__ import annotations
import asyncio
from telegram_safety import safe_callback_answer
from telegram import InlineKeyboardButton as Button,InlineKeyboardMarkup as Markup
from secure_handlers import SecureCallbackQueryHandler
from runtime import run_sync
from settings import SUPER_ADMIN_ID
from database import Database
from monitor_fleet import available_workspace_nodes,offer,approve_many,queue_installs,INSTALL_SCOPE


def _allowed(update):
    return bool(SUPER_ADMIN_ID and update.effective_user and update.effective_user.id==SUPER_ADMIN_ID)


async def manage(update,context):
    q=update.callback_query
    await safe_callback_answer(q, )
    if not _allowed(update):
        await safe_callback_answer(q, 'فقط مدیر اصلی مجاز است',show_alert=True);return
    db=Database()
    def get():
        rows=db.execute(f'''SELECT s.id,s.name,s.ip,s.port,s.ws_port,s.owner_id,s.location_type,
              COALESCE(a.agent_cert_pem,'')<>'' AS tls_enrolled,
              COALESCE(a.agent_token,'')<>'' AS token_configured,
              COALESCE(f.enabled,FALSE) AS enabled,(f.approved_by IS NOT NULL) AS approved,
              COALESCE(f.relay_ready,FALSE) AS relay_ready,
              EXISTS(SELECT 1 FROM monitor_fleet_nodes offered WHERE offered.server_id=s.id AND offered.offered_by=s.owner_id AND offered.admin_only=FALSE) AS owner_opted_in
            FROM servers s LEFT JOIN agent_nodes a ON a.id=s.agent_id AND a.ip=s.ip AND a.ssh_port=s.port AND a.ws_port=s.ws_port
            LEFT JOIN monitor_fleet_nodes f ON f.server_id=s.id
            WHERE s.is_active=1 AND s.location_type IN ('ir','ext')
              AND ({INSTALL_SCOPE} OR EXISTS(SELECT 1 FROM monitor_fleet_nodes offered WHERE offered.server_id=s.id AND offered.offered_by=s.owner_id)
                   OR f.enabled=TRUE)
            ORDER BY CASE WHEN s.location_type='ir' THEN 0 ELSE 1 END,s.id LIMIT 250''',(int(SUPER_ADMIN_ID),int(SUPER_ADMIN_ID),int(SUPER_ADMIN_ID)),fetch='all')
        options={int(row['id']):dict(row) for row in rows or []}
        return options
    options=await run_sync(get)
    selected=context.user_data.get('fleet_checked')
    if selected is None:
        selected=[]
    selected=sorted(set(selected).intersection(list(options)[:40]))
    context.user_data['fleet_checked']=selected
    buttons=[]
    for sid,item in list(options.items())[:40]:
        prefix='☑️' if sid in selected else '⬜️'
        region='IR' if item.get('location_type')=='ir' else 'EXT'
        state='TLS' if item.get('tls_enrolled') and item.get('token_configured') else 'NO-AGENT'
        enabled='🟢 ' if item.get('enabled') and item.get('approved') else ''
        buttons.append([Button(f'{prefix} {enabled}[{region}/{state}] {item["name"][:20]} • {str(item.get("ip",""))[:18]}',callback_data=f'fleet_pick_{sid}')])
    buttons.extend([[Button('🔎 بررسی نسخه Agentها',callback_data='fleet_versions')],
                    [Button('✅ تأیید نودهای انتخاب‌شده',callback_data='fleet_apply')],
                    [Button('🧩 نصب Agent روی انتخاب‌ها',callback_data='fleet_install_prepare')],
                    [Button('🔙 بازگشت',callback_data='monitor_settings_panel')]])
    text=('🛰 **مدیریت Agentهای ایران و خارج**\n\n'
          'ابتدا مسیر مرکزی بررسی می‌شود. پس از اختلال شبکه و موفقیت مسیر ایران، این مسیر تا سه ساعت اولویت دارد.\n\n'
          'نصب گروهی روی سرورهای مدیر اصلی و فضای کاری مشترک دارای دسترسی فنی مجاز است. اشتراک Agent با سایر حساب‌ها نیازمند پیشنهاد مالک است.\n\n'
          'نشان TLS یعنی گواهی/توکن ثبت شده است؛ NO-AGENT یعنی ابتدا نصب/تعمیر لازم است. انتخاب به‌تنهایی نصب یا تأیید ارتباط نیست.')
    if not options:text+='\n\nهیچ سرور فعالی در ایران یا خارج ثبت نشده است.'
    await q.edit_message_text(text,reply_markup=Markup(buttons),parse_mode='Markdown')


async def dispatch(update,context):
    q=update.callback_query;code=q.data
    if not _allowed(update):
        await safe_callback_answer(q, 'فقط مدیر اصلی مجاز است',show_alert=True);return
    if code.startswith('fleet_pick_'):
        sid=int(code.rsplit('_',1)[1]);ids=set(context.user_data.get('fleet_checked',[]))
        if sid in ids:ids.remove(sid)
        else:ids.add(sid)
        context.user_data['fleet_checked']=sorted(ids)
        return await manage(update,context)
    if code=='fleet_apply':
        ids=context.user_data.get('fleet_checked') or []
        if not ids:
            await safe_callback_answer(q, 'حداقل یک سرور را انتخاب کنید',show_alert=True);return
        await safe_callback_answer(q, )
        def save():
            approve_many(Database(),SUPER_ADMIN_ID,ids,True)
            return len(set(ids))
        try:
            total=await run_sync(save)
            await q.edit_message_text(f'✅ {total} نود در استخر فعال شد. فقط Agentهایی برای تست انتخاب می‌شوند که WSS سالم و تازه داشته باشند.',reply_markup=Markup([[Button('🔙 فهرست Agentها',callback_data='fleet_manage')]]))
        except PermissionError:
            await q.edit_message_text('❌ تأیید انجام نشد: یکی از Agentها برای اشتراک عمومی توسط مالک پیشنهاد نشده است. هیچ‌یک از انتخاب‌ها تغییر نکردند.',reply_markup=Markup([[Button('🔙 بازگشت',callback_data='fleet_manage')]]))
        except ValueError:
            await q.edit_message_text('⚠️ تأیید انجام نشد: حداکثر ۳۰ سرور فعال انتخاب کنید و ابتدا گواهی TLS، توکن و ثبت Agent را بررسی کنید. انتخاب‌ها تغییر نکردند.',reply_markup=Markup([[Button('🔙 بازگشت',callback_data='fleet_manage')]]))
        except Exception:
            await q.edit_message_text('❌ تأیید موقتاً ناموفق بود. وضعیت دیتابیس را بررسی کنید.',reply_markup=Markup([[Button('🔙 بازگشت',callback_data='fleet_manage')]]))
        return
    if code=='fleet_install_prepare':
        await safe_callback_answer(q, )
        ids=context.user_data.get('fleet_checked') or []
        await q.edit_message_text(f'🔧 **نصب چندتایی**\n\n{len(ids)} سرور انتخاب شده است. فقط سرورهای فعال در فضای دارای مجوز فنی نصب می‌شوند؛ نصب در تیم به معنی اشتراک عمومی Agent نیست.\n\n🔌 پورت ایجنت چگونه انتخاب شود؟',parse_mode='Markdown',reply_markup=Markup([
            [Button('پورت ثبت‌شده هر سرور',callback_data='fleet_install_stored')],
            [Button('🎲 پورت آزاد خودکار (۲۰۰۰۰ تا ۵۹۹۹۹)',callback_data='fleet_install_automatic')],
            [Button('🔙 بازگشت',callback_data='fleet_manage')]]))
        return
    if code.startswith('fleet_install_'):
        await safe_callback_answer(q, )
        mode=code.removeprefix('fleet_install_')
        if mode not in ('stored','automatic'):return
        ids=context.user_data.get('fleet_checked') or []
        if not ids:
            # Callback was already acknowledged; provide visible feedback.
            await q.edit_message_text('سروری انتخاب نشده است. به فهرست بازگردید.',reply_markup=Markup([[Button('🔙 فهرست',callback_data='fleet_manage')]]));return
        try:
            jobs=await run_sync(queue_installs,Database(),SUPER_ADMIN_ID,ids,mode)
            context.user_data['fleet_checked']=[]
            await q.edit_message_text(f'⏳ {len(jobs)} درخواست نصب در صف ثبت شد.\n\nشناسه عملیات: {", ".join(map(str,jobs))}\nپنل مدیر ← ایجنت‌های مانیتورینگ ← نصب چندتایی Agent ← آخرین عملیات نصب. نصب پس از بررسی واقعی WSS موفق اعلام می‌شود.',reply_markup=Markup([[Button('🔙 فهرست',callback_data='fleet_manage')]]))
        except PermissionError:
            await q.edit_message_text('❌ انتخاب مجاز نیست: سرور باید فعال، دارای منطقهٔ معتبر و در فضای دارای مجوز فنی باشد. مالک می‌تواند در ابزارهای پیشرفتهٔ سرور، مجوز نصب بدهد.',reply_markup=Markup([[Button('🔙 بازگشت',callback_data='fleet_manage')]]))
        except ValueError:
            await q.edit_message_text('⚠️ درخواست نصب با صف فعلی یا انتخاب سرورها تداخل دارد. وضعیت نصب‌های قبلی را در پنل بررسی کنید.',reply_markup=Markup([[Button('🔙 بازگشت',callback_data='fleet_manage')]]))
        except Exception:
            await q.edit_message_text('❌ ثبت نصب موقتاً ناموفق بود. اتصال دیتابیس را بررسی کنید؛ نصب تکراری انجام ندهید.',reply_markup=Markup([[Button('🔙 بازگشت',callback_data='fleet_manage')]]))


def register(app):
    # Schema installation belongs to the versioned post-init migration runner;
    # handler registration must not open PostgreSQL during module setup.
    app.add_handler(SecureCallbackQueryHandler(traffic_menu,pattern=r'^fleet_traffic$'))
    app.add_handler(SecureCallbackQueryHandler(traffic_reset,pattern=r'^fleet_meter_(?:reset|confirm)_\d+$'))
    app.add_handler(SecureCallbackQueryHandler(manage,pattern=r'^fleet_manage$'))
    app.add_handler(SecureCallbackQueryHandler(versions_menu,pattern=r'^fleet_versions$'))
    app.add_handler(SecureCallbackQueryHandler(dispatch,pattern=r'^fleet_(?:pick_\d+|apply|install_prepare|install_(?:stored|automatic))$'))


async def versions_menu(update,context):
    q=update.callback_query
    if not _allowed(update):
        await safe_callback_answer(q,'فقط مدیر اصلی مجاز است',show_alert=True);return
    await safe_callback_answer(q,'در حال بررسی نسخه‌ها…')
    selected=context.user_data.get('fleet_checked') or []
    ids=list(dict.fromkeys(int(value) for value in selected))[:12]
    if not ids:
        await q.edit_message_text('ابتدا Agentهای موردنظر را در فهرست انتخاب کنید.',
            reply_markup=Markup([[Button('بازگشت',callback_data='fleet_manage')]]));return
    from agent_inventory import check_versions
    import html
    rows=await run_sync(Database().execute,
        'SELECT id,name,ip,ws_port FROM servers WHERE is_active=1 AND id=ANY(%s) ORDER BY id',(ids,),fetch='all')
    report=await check_versions(rows)
    labels={'current':'✅ مطابق نسخه مرکزی','different':'🟡 بیلد/نسخه متفاوت',
            'incompatible':'🔴 پروتکل ناسازگار','unknown':'⚪ نامشخص'}
    text=['🔎 <b>بررسی نسخه Agentها</b>',f'نسخه هدف: {html.escape(report["expected_version"])}',
          'حداکثر ۱۲ Agent انتخاب‌شده در هر بررسی؛ گزارش کامل در پنل وب.']
    for item in report['nodes']:
        text.append(f'\n<b>{html.escape(item["name"][:60])}</b> — {labels[item["state"]]}\n'
                    f'Agent: {html.escape(str(item.get("agent_version") or "—"))} | '
                    f'بیلد: {html.escape(str(item.get("agent_build") or "—")[:12])}\n'
                    f'Xray: {html.escape(str(item.get("xray_version") or "—")[:40])} | '
                    f'Compat: {html.escape(str(item.get("xray_compat_version") or "—")[:40])}')
    await q.edit_message_text('\n'.join(text),parse_mode='HTML',
        reply_markup=Markup([[Button('بازگشت',callback_data='fleet_manage')]]))


def _gb(value):
    return f'{int(value or 0)/1073741824:,.3f} GB'


async def traffic_menu(update, context):
    """Root-only usage view; totals are WSS/relay bytes measured by Agent."""
    q=update.callback_query
    await safe_callback_answer(q, )
    if not _allowed(update):
        await safe_callback_answer(q, 'فقط مدیر اصلی مجاز است',show_alert=True)
        return
    from agent_traffic import admin_report
    rows=await run_sync(admin_report,Database(),SUPER_ADMIN_ID)
    buttons=[]
    text=['📊 <b>مصرف ارتباطی Agentها</b>',
          '📌 این اندازه‌گیری مجموع بایت‌های واقعی WSS و تونل SSH است؛ مصرف جداگانه Xray و ترافیک کل VPS نیست.',
          '⏱ نمونه‌برداری دوره‌ای است؛ بایت‌های بین خاموشی یا راه‌اندازی مجدد Agent ممکن است کامل ثبت نشده باشند.']
    import html
    for row in rows[:12]:
        text.append(f'\n🛰 <b>{html.escape(str(row["name"]))}</b> | #{row["agent_id"]}'
                    f' | مالک: <code>{row["owner_id"]}</code>\n'
                    f'کل پس از آخرین ریست: {_gb(row["total"])}\n'
                    f'امروز: {_gb(row["today"])} | ۷ روز: {_gb(row["week"])} | ۳۰ روز: {_gb(row["month"])}\n'
                    f'آخرین نمونه: {html.escape(str(row["sampled_at"] or "ثبت نشده"))}')
        buttons.append([Button(f'🔄 ریست شمارنده {str(row["name"])[:19]}',callback_data=f'fleet_meter_reset_{row["agent_id"]}')])
    if not rows:text.append('\nهنوز اطلاعات قابل‌اندازه‌گیری دریافت نشده است.')
    buttons.append([Button('🔁 تازه‌سازی',callback_data='fleet_traffic')])
    buttons.append([Button('⬅️ مدیریت',callback_data='v6_admin')])
    await q.edit_message_text('\n'.join(text)[:3950],parse_mode='HTML',reply_markup=Markup(buttons[:14]))


async def traffic_reset(update,context):
    q=update.callback_query
    await safe_callback_answer(q, )
    if not _allowed(update):
        await safe_callback_answer(q, 'فقط مدیر اصلی مجاز است',show_alert=True);return
    bits=q.data.split('_')
    try:agent_id=int(bits[-1]);confirmed='confirm' in bits
    except ValueError:return
    if not confirmed:
        await q.edit_message_text(f'⚠️ بازنشانی نمایش مصرف Agent شماره {agent_id}؟\nداده‌های تاریخی برای بررسی و حسابرسی حفظ می‌شوند.',reply_markup=Markup([
           [Button('✅ تأیید ریست',callback_data=f'fleet_meter_confirm_{agent_id}')],
           [Button('❌ انصراف',callback_data='fleet_traffic')]]))
        return
    from agent_traffic import reset_meter
    try:
        epoch=await run_sync(reset_meter,Database(),SUPER_ADMIN_ID,agent_id)
        await q.edit_message_text(f'✅ شمارنده Agent شماره {agent_id} بازنشانی شد. دوره جدید: {epoch}\nآمار قبلی حذف نشده است.',reply_markup=Markup([[Button('⬅️ گزارش‌ها',callback_data='fleet_traffic')]]))
    except Exception:
        await q.edit_message_text('❌ ریست ناموفق بود؛ ابتدا باید یک نمونه مصرف معتبر دریافت شده باشد.',reply_markup=Markup([[Button('⬅️ بازگشت',callback_data='fleet_traffic')]]))
