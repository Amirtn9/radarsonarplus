"""Beginner-friendly reciprocal workspace invitation and server IP wizard.

No agent or WebSocket settings are changed here.
"""
from __future__ import annotations
import asyncio
from telegram_safety import safe_callback_answer
import html
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M
from telegram.ext import ConversationHandler, filters
from secure_handlers import SecureCallbackQueryHandler as CQ, SecureMessageHandler as MH, SecureCommandHandler as CH
from bot_logic_mod.base import db
from workspace_service import WorkspaceService, WorkspaceError, validate_ip
from v6_ui import show
from runtime import run_sync

INVITEE, NEW_IP, CONFIRM_IP = 6401,6402,6403


def service():
    return WorkspaceService(db)


def back(callback):
    return M([[B('⬅️ بازگشت',callback_data=callback)],[B('🏠 خانه',callback_data='main_menu')]])


async def broadcast(context, actor:int, action:str, detail:str):
    """Best-effort partner alerts; never leak SSH secrets, config URLs or tokens."""
    try:
        people=await run_sync(service().members,actor)
    except Exception:
        return
    for peer in people:
        if peer==int(actor):continue
        try:
            await context.bot.send_message(peer, f'🔔 تغییر در فضای کاری مشترک\n\n👤 انجام‌دهنده: {actor}\n🛠 اقدام: {action}\n📋 جزئیات: {detail[:350]}\n\nاین تغییر برای همه اعضا اعمال شده است.')
        except Exception:
            # User may have blocked the bot. Core mutation must not be rolled back.
            pass


async def team_home(update,context):
    actor=update.effective_user.id
    members=await run_sync(service().members,actor)
    leader=await run_sync(service().owner,actor)
    txt=('👥 <b>فضای کاری مشترک</b>\n\n'
         'در این بخش می‌توانید سرورها، کانفیگ‌ها، گروه‌ها و تنظیمات فنی را با همکاران به اشتراک بگذارید.\n'
         'ادغام فقط با موافقت فرد دعوت‌شده انجام می‌شود. اعضا پس از خروج فضای مستقل خواهند داشت؛ منابع منتقل‌شده در تیم باقی می‌مانند.\n\n'
         f'👤 مدیر فضا: <code>{leader}</code>\n'
         f'👥 اعضا: {len(members)}\n' + '\n'.join(f'• <code>{m}</code>' for m in members[:20]) +
         '\n\n💳 اعتبار، کیف پول و پرداخت‌های هر حساب خصوصی باقی می‌ماند.')
    buttons=[[B('🤝 درخواست هم‌گروهی',callback_data='ui_team_invite')]] if actor==leader else []
    if actor==leader:
        buttons.append([B('مجوزهای نصب Agent من',callback_data='ui_grant_list_0')])
    context.user_data.pop('team_successor',None)
    if actor==leader and len(members)>1:
        buttons.append([B('انتقال مدیریت و خروج',callback_data='ui_team_pick_0')])
    if actor!=leader:
        buttons.append([B('🚪 خروج از تیم',callback_data='ui_team_leave')])
    buttons += [[B('⬅️ حساب و تیم',callback_data='v6_account')],[B('🏠 صفحه اصلی',callback_data='main_menu')]]
    await show(update,txt,M(buttons))


async def invite_start(update,context):
    actor=update.effective_user.id
    owner=await run_sync(service().owner,actor)
    if actor!=owner:
        await show(update,'تنها مدیر فضای کاری می‌تواند همکار جدید دعوت کند.',back('ui_team_home'))
        return ConversationHandler.END
    await show(update,'🤝 <b>دعوت همکار | مرحله ۱ از ۲</b>\n\nآیدی عددی تلگرام همکارتان را ارسال کنید.\nاو باید قبلاً ربات را Start کرده باشد.\n\nمثال: <code>123456789</code>',back('ui_team_cancel'))
    return INVITEE


async def invite_submit(update,context):
    raw=(update.effective_message.text or '').strip()
    if not raw.isascii() or not raw.isdecimal():
        await update.message.reply_text('❌ فقط آیدی عددی تلگرام را وارد کنید. یا /cancel را بزنید.')
        return INVITEE
    target=int(raw)
    try:
        request_id=await run_sync(service().request,update.effective_user.id,target)
    except (ValueError,WorkspaceError) as err:
        await update.message.reply_text(str(err),reply_markup=back('ui_team_home'))
        return ConversationHandler.END
    actor=update.effective_user
    name=html.escape(actor.full_name or str(actor.id))
    txt=(f'🤝 <b>درخواست ادغام فضای کاری</b>\n\n'
         f'👤 <b>{name}</b> (شناسه <code>{actor.id}</code>) از شما درخواست همکاری کرده است.\n\n'
         'در صورت تأیید، سرورها (همراه اطلاعات SSH)، کانفیگ‌ها، گروه‌ها و تنظیمات فنی شما به فضای کاری ایشان منتقل می‌شوند. '
         'از آن پس اضافه‌کردن یا حذف منابع برای هر دو نفر اعمال می‌شود. اگر تنظیماتی متناقض باشد، مقدار مدیر فضای کاری اولویت دارد.\n'
         '⚠️ اعضای دارای نقش مدیریتی می‌توانند سرور مشترک را ویرایش یا حذف کنند. پس از خروج، منابع منتقل‌شده در تیم باقی می‌مانند و عضو فضای مستقل خواهد داشت.\n'
         '💳 کیف پول و اطلاعات پرداخت مشترک نمی‌شود.\n\n'
         'آیا با ادغام موافق هستید؟')
    kb=M([[B('✅ تأیید ادغام',callback_data=f'ui_team_yes_{request_id}')],
          [B('❌ رد درخواست',callback_data=f'ui_team_no_{request_id}')]])
    try:
        await context.bot.send_message(target,txt,parse_mode='HTML',reply_markup=kb)
    except Exception:
        await run_sync(service().cancel_request,actor.id,request_id)
        await update.message.reply_text('⚠️ پیام دعوت به مقصد نرسید و درخواست لغو شد. از همکارتان بخواهید ابتدا ربات را باز کند.',reply_markup=back('ui_team_home'))
    else:
        await update.message.reply_text('✅ درخواست ارسال شد. ادغام فقط پس از قبول همکارتان انجام می‌شود.',reply_markup=back('ui_team_home'))
    return ConversationHandler.END


async def decide(update,context):
    raw=update.callback_query.data.split('_')
    if raw[2]=='yes':
        await show(update,'⚠️ <b>تأیید نهایی ادغام اطلاعات</b>\n\n'
            'با عضویت در این تیم، سرورها، تنظیمات فنی و کانفیگ‌های شما با فضای تیم ادغام می‌شوند. '
            'اعضای دارای دسترسی مدیریتی می‌توانند منابع مشترک را مدیریت یا حذف کنند.\n\n'
            'پس از خروج، منابع ادغام‌شده در تیم می‌مانند و فضای مستقل جدیدی برای شما در نظر گرفته می‌شود. '
            'کیف پول، پرداخت‌ها و اشتراک شخصی شما منتقل یا پاک نمی‌شوند.\n\n'
            'آیا از این ادغام مطمئن هستید؟',
            M([[B('✅ تأیید نهایی ادغام',callback_data=f'ui_team_confirm_{int(raw[3])}')],
               [B('❌ رد درخواست',callback_data=f'ui_team_no_{int(raw[3])}')]]))
        return
    accept=raw[2]=='confirm'
    try:
        owner,accepted=await run_sync(service().decide,update.effective_user.id,int(raw[3]),accept)
    except WorkspaceError as exc:
        await show(update,'❌ '+html.escape(str(exc)),back('ui_team_home'))
        return
    except Exception:
        await show(update,'❌ ادغام ثبت نشد. اطلاعات قبلی محفوظ است؛ وضعیت ظرفیت اشتراک و دیتابیس را بررسی کنید.',back('ui_team_home'))
        return
    if accepted:
        await show(update,'✅ <b>ادغام انجام شد.</b>\n\nاکنون فهرست سرورها، کانفیگ‌ها و تنظیمات فنی برای همه اعضا یکسان است.',back('ui_team_home'))
        await broadcast(context,update.effective_user.id,'پذیرش دعوت و ادغام فضا',f'کاربر {update.effective_user.id} وارد فضای مشترک شد.')
    else:
        await show(update,'درخواست رد شد. هیچ داده‌ای منتقل نشد.',back('ui_team_home'))
        try: await context.bot.send_message(owner,f'❌ کاربر {update.effective_user.id} درخواست هم‌گروهی را رد کرد.')
        except Exception: pass


async def transfer_team(update,context):
    uid=update.effective_user.id
    _,_,action,number=update.callback_query.data.split('_')
    value=int(number)
    svc=service()
    chosen=context.user_data.pop('team_successor',None)
    try:
        if await run_sync(svc.owner,uid)!=uid:
            raise WorkspaceError('فقط مدیر فعلی امکان انتقال دارد.')
        peers=[m for m in await run_sync(svc.members,uid) if m!=uid]
        if action=='pick':
            rows=[[B(str(m),callback_data=f'ui_team_choose_{m}')] for m in peers[value:value+15]]
            if value+15<len(peers):
                rows.append([B('صفحه بعد',callback_data=f'ui_team_pick_{value+15}')])
            rows.append([B('انصراف',callback_data='ui_team_home')])
            await show(update,'جانشین خود را انتخاب کنید.',M(rows))
            return
        if value not in peers:
            raise WorkspaceError('عضو انتخاب‌شده معتبر نیست.')
        if action=='choose':
            context.user_data['team_successor']=value
            await show(update,f'مدیریت به عضو <code>{value}</code> منتقل شود؟ شما از تیم خارج می‌شوید. منابع در تیم می‌مانند، توکن‌های API شما برای این تیم باطل می‌شوند و ظرفیت تیم ممکن است کاهش یابد.',
                M([[B('تأیید انتقال و خروج',callback_data=f'ui_team_transfer_{value}')],
                   [B('انصراف',callback_data='ui_team_home')]]))
            return
        if action!='transfer' or chosen!=value:
            raise WorkspaceError('جانشین را دوباره انتخاب کنید.')
        await run_sync(svc.transfer_and_leave,uid,value)
    except WorkspaceError as exc:
        await show(update,html.escape(str(exc)),back('ui_team_home'))
        return
    except Exception:
        await show(update,'انتقال تأیید نشد. وضعیت تیم را بررسی کنید.',back('ui_team_home'))
        return
    context.user_data.pop('pro_workspace',None)
    context.user_data.pop('fleet_checked',None)
    await show(update,'مدیریت منتقل شد و شما از تیم خارج شدید.',back('ui_team_home'))


async def leave_team(update,context):
    if update.callback_query.data=='ui_team_leave':
        await show(update,'⚠️ <b>خروج از فضای مشترک</b>\n\n'
            'دسترسی شما به منابع مشترک قطع می‌شود. سرورها، کانفیگ‌ها و تنظیمات منتقل‌شده در تیم باقی می‌مانند. '
            'حساب شخصی، پرداخت‌ها و اشتراک مستقل شما حفظ می‌شوند. ادامه می‌دهید؟',
            M([[B('✅ خروج از تیم',callback_data='ui_team_leave_confirm')],
               [B('❌ انصراف',callback_data='ui_team_home')]]))
        return
    try:
        await run_sync(service().leave,update.effective_user.id)
    except WorkspaceError as exc:
        await show(update,'❌ '+html.escape(str(exc)),back('ui_team_home'))
        return
    except Exception:
        await show(update,'❌ خروج ثبت نشد؛ دوباره تلاش کنید.',back('ui_team_home'))
        return
    context.user_data.pop('pro_workspace',None)
    context.user_data.pop('fleet_checked',None)
    await show(update,'✅ شما از تیم جدا شدید. منابع تیم حفظ شده و اکنون می‌توانید منابع مستقل خود را ثبت کنید.',back('ui_team_home'))


def server_heading(server, title):
    """Same high-level server identity across all submenus; no new SSH poll."""
    def value(key, unit=''):
        item=server.get(key)
        return 'نامشخص' if item is None else html.escape(str(item))+unit
    return (f'{title}\n'
            f'🖥 <b>{html.escape(str(server.get("name") or "سرور"))}</b>\n'
            f'🌐 IP: <code>{html.escape(str(server.get("ip") or "?"))}</code>\n'
            f'📶 وضعیت: {html.escape(str(server.get("last_status") or "نامشخص"))}\n'
            f'🧠 CPU: {value("last_cpu","٪")} | 💾 RAM: {value("last_ram","٪")}\n'
            f'🛰 Agent: {html.escape(str(server.get("last_agent_status") or "نامشخص"))}\n'
            '━━━━━━━━━━━━━━\n')


async def server_tools(update,context):
    sid=int(update.callback_query.data.rsplit('_',1)[1])
    server=await run_sync(db.get_server_for_user,sid,update.effective_user.id)
    if not server:
        await safe_callback_answer(update.callback_query, 'این سرور در دسترس نیست.',show_alert=True);return
    buttons=[
        [B('📊 گزارش کامل',callback_data=f'act_fullreport_{sid}')],
        [B('🌐 تست ارتباط ایران',callback_data=f'act_checkhost_{sid}')],
        [B('🛡 تحلیل هوشمند اعتبار IP',callback_data=f'act_ipreputation_{sid}')],
        [B('🔐 بررسی و تأیید کلید SSH',callback_data=f'ssh_existing_{sid}')],
        [B('🚀 تست سرعت',callback_data=f'act_speedtest_{sid}'),B('📉 نمودار مصرف',callback_data=f'act_chart_{sid}')],
        [B('🧹 پاکسازی RAM',callback_data=f'act_clearcache_{sid}')],
        [B('⬅️ جزئیات سرور',callback_data=f'detail_{sid}')]]
    await show(update,server_heading(server,'🧰 <b>ابزارهای سرور</b>')+'ابزار مورد نظر را انتخاب کنید.',M(buttons))


async def server_settings(update,context):
    sid=int(update.callback_query.data.rsplit('_',1)[1])
    server=await run_sync(db.get_server_for_user,sid,update.effective_user.id)
    if not server:
        await safe_callback_answer(update.callback_query, 'سرور در دسترس نیست.',show_alert=True);return
    await show(update,server_heading(server,'⚙️ <b>تنظیمات سرور</b>')+'برای تغییر هر مورد یک مرحله جدید باز می‌شود.',
         M([[B('🌐 تغییر IP',callback_data=f'ui_ip_start_{sid}'),B('📅 تنظیم انقضا',callback_data=f'act_editexpiry_{sid}')],
            [B('⚙️ DNS',callback_data=f'act_dns_{sid}')],
            [B('⚠️ حذف سرور',callback_data=f'ui_delete_{sid}')],
            [B('⬅️ بازگشت',callback_data=f'detail_{sid}')]]))


async def install_permission(update,context):
    import secrets
    from settings import SUPER_ADMIN_ID
    from monitor_fleet import set_install_grant
    actor=update.effective_user.id
    action,raw=update.callback_query.data.split('_')[-2:]
    pending=context.user_data.pop('install_permission',None)
    try:
        if action=='list':
            rows=await run_sync(db.execute,'''SELECT s.id,s.name FROM servers s
                JOIN sonar_install_grants g ON g.server_id=s.id AND g.owner_id=s.owner_id
                WHERE s.owner_id=%s AND s.id>%s ORDER BY s.id LIMIT 9''',(actor,int(raw)),'all')
            buttons=[[B(f"#{r['id']} · {str(r['name'])[:40]}",callback_data=f"ui_grant_view_{r['id']}")] for r in rows[:8]]
            if len(rows)>8:
                buttons.append([B('مجوزهای بعدی',callback_data=f"ui_grant_list_{rows[7]['id']}")])
            buttons.append([B('بازگشت',callback_data='ui_team_home')])
            await show(update,'برای بررسی و لغو مجوز نصب، سرور را انتخاب کنید.' if rows else 'مجوز فعالی در این صفحه وجود ندارد.',M(buttons))
            return
        if action=='confirm':
            if not pending or pending[0]!=raw or pending[1]!=actor or pending[3]!=SUPER_ADMIN_ID:
                raise ValueError
            _,_,sid,admin,revision=pending
            await run_sync(set_install_grant,db,actor,sid,admin,True,revision)
            await show(update,'مجوز نصب Agent ثبت شد.',back(f'ui_server_advanced_{sid}'))
            return
        sid=int(raw)
        if action=='revoke':
            await run_sync(set_install_grant,db,actor,sid,SUPER_ADMIN_ID,False)
            await show(update,'مجوز نصب لغو شد. عملیات در حال اجرا ممکن است به پایان برسد.',back('ui_grant_list_0'))
            return
        row=await run_sync(db.execute,"""SELECT s.name,s.ip,s.port,s.xmin::text AS revision,
            g.admin_id FROM servers s LEFT JOIN sonar_install_grants g ON g.server_id=s.id
            WHERE s.id=%s AND s.owner_id=%s""",(sid,actor),'one')
        if not row or actor==SUPER_ADMIN_ID or not SUPER_ADMIN_ID:raise PermissionError
        label=html.escape(f"{row['name']} • {row['ip']}:{row['port']}")
        if row['admin_id']:
            msg=f"مجوز نصب Agent برای مدیر {row['admin_id']} روی {label} فعال است. لغو مجوز، نصب‌های در صف را لغو می‌کند."
            button=B('لغو مجوز نصب',callback_data=f'ui_grant_revoke_{sid}')
        else:
            nonce=secrets.token_hex(10)
            context.user_data['install_permission']=(nonce,actor,sid,SUPER_ADMIN_ID,row['revision'])
            msg=(f'آیا مدیر {SUPER_ADMIN_ID} اجازه داشته باشد روی {label} با دسترسی SSH ذخیره‌شده Agent نصب یا دوباره نصب کند؟ '
                 'این مجوز تا زمان لغو معتبر است و برای هر نصب تأیید مجدد نمی‌خواهد. اشتراک عمومی و اجرای آزاد فرمان مجاز نمی‌شود.')
            button=B('تأیید مجوز نصب',callback_data=f'ui_grant_confirm_{nonce}')
        await show(update,msg,M([[button],[B('بازگشت',callback_data=f'ui_server_advanced_{sid}')]]))
    except (ValueError,PermissionError):
        await show(update,'مجوز تغییر نکرد. مالکیت و مشخصات سرور را مجدداً بررسی کنید.',back('v6_servers'))


async def server_advanced(update,context):
    sid=int(update.callback_query.data.rsplit('_',1)[1])
    srv=await run_sync(db.get_server_for_user,sid,update.effective_user.id)
    if not srv:
        await safe_callback_answer(update.callback_query, 'سرور در دسترس نیست.',show_alert=True);return
    from settings import SUPER_ADMIN_ID
    context.user_data.pop('install_permission',None)
    grants=[]
    if srv.get('owner_id')==update.effective_user.id and update.effective_user.id!=SUPER_ADMIN_ID:
        grants=[[B('مدیریت مجوز نصب Agent',callback_data=f'ui_grant_view_{sid}')]]
    kb=M(grants+[
      [B('🏢 اطلاعات دیتاسنتر',callback_data=f'act_datacenter_{sid}'),B('📝 گزارش جهانی',callback_data=f'act_fullreport_{sid}')],
      [B('🛡 تحلیل هوشمند اعتبار IP',callback_data=f'act_ipreputation_{sid}')],
      [B('📥 نصب ابزار سرعت',callback_data=f'act_installspeed_{sid}'),B('📦 بروزرسانی مخازن',callback_data=f'act_repoupdate_{sid}')],
      [B('💎 ارتقای سیستم',callback_data=f'act_fullupdate_{sid}'),B('🧹 پاکسازی دیسک',callback_data=f'act_cleandisk_{sid}')],
      [B('🛠 اجرای اسکریپت',callback_data=f'act_installscript_{sid}'),B('🧩 نصب/رفع ایجنت',callback_data=f'act_installagent_{sid}')],
      [B('📜 لاگ ایجنت',callback_data=f'act_agentlog_{sid}')],
      [B('⚠️ ریستارت سرور',callback_data=f'act_reboot_{sid}')],
      [B('⬅️ جزئیات سرور',callback_data=f'detail_{sid}')],
    ])
    await show(update,server_heading(srv,'🛠 <b>امکانات پیشرفته</b>')+'این عملیات ممکن است تنظیمات سرور را تغییر دهند؛ با دقت انتخاب کنید.',kb)


async def delete_confirm(update,context):
    sid=int(update.callback_query.data.rsplit('_',1)[1])
    srv=await run_sync(db.get_server_for_user,sid,update.effective_user.id)
    if not srv:
        await safe_callback_answer(update.callback_query, 'دسترسی ندارید.',show_alert=True);return
    await show(update,f'⚠️ <b>حذف سرور {html.escape(srv["name"])}</b>\n\nاین سرور برای تمام هم‌گروهی‌ها حذف می‌شود. مطمئن هستید؟',
         M([[B('🗑 بله، حذف شود',callback_data=f'act_del_{sid}')],
            [B('نه، بازگشت',callback_data=f'ui_server_settings_{sid}')]]))


async def wizard_home(update,context):
    context.user_data.pop('ui_ip_sid',None)
    context.user_data.pop('ui_ip_address',None)
    from bot_logic_mod.menu import main_menu
    await main_menu(update,context)
    return ConversationHandler.END


async def cancel_team(update,context):
    await show(update,'دعوت همکار لغو شد. هیچ درخواستی ارسال نشد.',back('ui_team_home'))
    return ConversationHandler.END


async def ip_start(update,context):
    sid=int(update.callback_query.data.rsplit('_',1)[1])
    srv=await run_sync(db.get_server_for_user,sid,update.effective_user.id)
    if not srv:
        await safe_callback_answer(update.callback_query, 'سرور در دسترس نیست.',show_alert=True);return ConversationHandler.END
    context.user_data['ui_ip_sid']=sid
    await show(update,f'🌐 <b>ویرایش آدرس سرور | مرحله ۱ از ۲</b>\n\n'
         f'سرور: {html.escape(srv["name"])}\n'
         f'IP فعلی: <code>{html.escape(srv["ip"])}</code>\n\n'
         'IP جدید را ارسال کنید.\nتنظیمات Agent و WebSocket تغییر نمی‌کنند؛ اگر آدرس Agent هم عوض شده باشد لازم است اتصال آن را جداگانه بررسی کنید.',M([[B('❌ انصراف از تغییر IP',callback_data='ui_ip_cancel')],
             [B('🏠 خانه',callback_data='main_menu')]]))
    return NEW_IP


async def ip_input(update,context):
    try: address=validate_ip(update.effective_message.text or '')
    except WorkspaceError as exc:
        await update.message.reply_text(f'❌ {exc}');return NEW_IP
    context.user_data['ui_ip_address']=address
    sid=context.user_data['ui_ip_sid']
    await update.message.reply_text(f'🌐 مرحله ۲ از ۲\n\nآدرس جدید: {address}\nآیا تغییر برای تمام اعضای فضای کاری ثبت شود؟',
        reply_markup=M([[B('✅ ثبت IP جدید',callback_data='ui_ip_save')],
                        [B('❌ انصراف',callback_data='ui_ip_cancel')]]))
    return CONFIRM_IP


async def ip_save(update,context):
    sid=context.user_data.pop('ui_ip_sid',None)
    new=context.user_data.pop('ui_ip_address',None)
    if not sid or not new:
        await show(update,'زمان عملیات به پایان رسید.',back('v6_servers'));return ConversationHandler.END
    try: name,old,ip=await run_sync(service().change_server_ip,update.effective_user.id,sid,new)
    except WorkspaceError as exc:
        await show(update,'❌ '+html.escape(str(exc)),back('v6_servers'));return ConversationHandler.END
    await show(update,f'✅ IP سرور <b>{html.escape(name)}</b> تغییر کرد.\n<code>{html.escape(old)}</code> ← <code>{html.escape(ip)}</code>',back(f'ui_server_settings_{sid}'))
    return ConversationHandler.END


async def cancel_ip(update,context):
    sid=context.user_data.pop('ui_ip_sid',None)
    context.user_data.pop('ui_ip_address',None)
    await show(update,'ویرایش IP لغو شد.',back(f'ui_server_settings_{sid}' if sid else 'v6_servers'))
    return ConversationHandler.END


def register(app):
    app.add_handler(CQ(team_home,pattern='^ui_team_home$'),group=0)
    app.add_handler(CQ(decide,pattern=r'^ui_team_(yes|no|confirm)_[0-9]+$'),group=0)
    app.add_handler(CQ(transfer_team,pattern=r'^ui_team_(pick|choose|transfer)_[0-9]+$'),group=0)
    app.add_handler(CQ(leave_team,pattern=r'^ui_team_leave(?:_confirm)?$'),group=0)
    app.add_handler(CQ(server_tools,pattern=r'^ui_server_tools_[0-9]+$'),group=0)
    app.add_handler(CQ(server_settings,pattern=r'^ui_server_settings_[0-9]+$'),group=0)
    app.add_handler(CQ(delete_confirm,pattern=r'^ui_delete_[0-9]+$'),group=0)
    app.add_handler(CQ(install_permission,pattern=r'^ui_grant_(?:(?:view|revoke|list)_[0-9]{1,19}|confirm_[a-f0-9]{20})$'),group=0)
    app.add_handler(CQ(server_advanced,pattern=r'^ui_server_advanced_[0-9]+$'),group=0)
    app.add_handler(ConversationHandler(
        entry_points=[CQ(invite_start,pattern='^ui_team_invite$')],
        states={INVITEE:[MH(filters.TEXT & ~filters.COMMAND,invite_submit)]},
        fallbacks=[CQ(cancel_team,pattern='^ui_team_cancel$'),CQ(wizard_home,pattern='^main_menu$'),CH('cancel',cancel_team)],allow_reentry=True),group=0)
    app.add_handler(ConversationHandler(
        entry_points=[CQ(ip_start,pattern=r'^ui_ip_start_[0-9]+$')],
        states={NEW_IP:[MH(filters.TEXT & ~filters.COMMAND,ip_input)],
                CONFIRM_IP:[CQ(ip_save,pattern='^ui_ip_save$'),CQ(cancel_ip,pattern='^ui_ip_cancel$')]},
        fallbacks=[CQ(cancel_ip,pattern='^ui_ip_cancel$'),CQ(wizard_home,pattern='^main_menu$'),CH('cancel',cancel_ip)],allow_reentry=True),group=0)
