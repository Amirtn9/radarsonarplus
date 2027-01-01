"""
Auto-split module from original bot_logic.py
Section: servers
"""
from callback_utils import safe_answer

from bot_logic_mod.base import *  # noqa
from access_policy import parse_server_action, has_premium, valid_agent_port
from ssh_support import normalize_host, ssh_port, scan_host_key, trust_host_key, describe_ssh_error
from runtime import spawn_background

# 🛠 SERVER & GROUP MANAGEMENT
# ==============================================================================
async def groups_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    groups = db.get_user_groups(update.effective_user.id)
    reply_markup = keyboard.groups_menu_kb(groups)
    await safe_edit_message(update, "📂 **مدیریت گروه‌های سرورها**\nبرای افزودن گروه جدید یا حذف گروه موجود انتخاب کنید.", reply_markup=reply_markup)

async def add_group_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await safe_edit_message(update, "📝 **نام گروه جدید را وارد کنید:**", reply_markup=keyboard.get_cancel_markup())
    return GET_GROUP_NAME

async def get_group_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = (update.message.text or '').strip()
    if not name or len(name) > 80:
        await update.message.reply_text('❌ نام گروه باید بین ۱ تا ۸۰ نویسه باشد.')
        return GET_GROUP_NAME
    if not db.add_group(update.effective_user.id, name):
        await update.message.reply_text('⚠️ این نام گروه قبلاً ثبت شده؛ نام دیگری وارد کنید.')
        return GET_GROUP_NAME
    await update.message.reply_text('✅ گروه ثبت شد. برای ادامه، مدیریت گروه‌ها را باز کنید.',
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton('📂 مدیریت گروه‌ها', callback_data='groups_menu')],
            [InlineKeyboardButton('⬅️ بخش قبلی', callback_data='v6_return')]]))
    return ConversationHandler.END

async def delete_group_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db.delete_group(int(update.callback_query.data.split('_')[1]), update.effective_user.id)
    await groups_menu(update, context)

async def _server_quota_message(uid):
    if uid == SUPER_ADMIN_ID:
        return None
    owner = await run_sync(db.workspace_owner,uid)
    used = len(await run_sync(db.get_all_user_servers,uid))
    limit = await run_sync(db.workspace_server_limit,uid)
    if used < limit:
        return None
    detail = f"⛔️ سقف مجاز افزودن سرور: {used} از {limit} استفاده شده است."
    if owner != uid:
        detail += "\nاین سهمیه متعلق به فضای کاری مشترک است؛ برای افزایش ظرفیت، مالک فضا باید اقدام کند."
    else:
        detail += "\nاز بخش اشتراک و خرید یا مدیریت سرورها اقدام کنید."
    return detail + "\nمنوی اصلی و سرورهای قبلی همچنان در دسترس هستند."

async def _guard_server_add(update):
    message = await _server_quota_message(update.effective_user.id)
    if not message:return True
    await safe_edit_message(update,message,reply_markup=keyboard.back_btn('v6_home','⬅️ منوی اصلی'),parse_mode=None)
    return False

async def add_server_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _guard_server_add(update):return ConversationHandler.END
    await safe_edit_message(update, "🖥 **افزودن سرور | مرحله ۱ از ۷**\n\nیک نام ساده برای سرور انتخاب کنید. مثلاً: سرور تهران", reply_markup=keyboard.get_cancel_markup())
    return GET_NAME

async def add_server_start_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _guard_server_add(update):return ConversationHandler.END
    reply_markup = keyboard.add_server_method_kb()
    txt = "➕ **افزودن سرور جدید**\n\nلطفاً روش مورد نظر خود را انتخاب کنید:\n\n1️⃣ **مرحله به مرحله:** ربات سوال می‌پرسد و شما پاسخ می‌دهید.\n2️⃣ **سریع (خطی):** تمام اطلاعات را در یک پیام می‌فرستید (مناسب برای افزودن همزمان چند سرور)."
    if update.callback_query: await safe_edit_message(update, txt, reply_markup=reply_markup)
    else: await update.message.reply_text(txt, reply_markup=reply_markup)
    return SELECT_ADD_METHOD

async def add_server_step_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _guard_server_add(update):return ConversationHandler.END
    await safe_answer(update.callback_query, )
    await update.callback_query.message.reply_text("🖥 **افزودن سرور | مرحله ۱ از ۷**\n\nیک نام ساده برای سرور انتخاب کنید. مثلاً: سرور تهران", reply_markup=keyboard.get_cancel_markup())
    return GET_NAME

async def add_server_linear_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _guard_server_add(update):return ConversationHandler.END
    await safe_answer(update.callback_query, )
    txt = "⚡️ **افزودن سریع سرورها**\n\nلطفاً مشخصات سرورها را به صورت **6 خطی** ارسال کنید.\nهر سرور باید دقیقاً در 6 خط زیر هم باشد:\n1. نام سرور\n2. آی‌پی\n3. پورت\n4. یوزرنیم\n5. پسورد\n6. موقعیت (ir برای ایران / ext برای خارج)\n\n⚠️ **نکته:** پس از خط موقعیت، سرور بعدی را شروع کنید. نمونه زیر ساختگی است؛ جای‌نگهدارنده‌ها را با اطلاعات خودتان جایگزین کنید.\n\n💡 **مثال:**\n`Server A`\n`192.0.2.10`\n`22`\n`<SSH_USER>`\n`<SSH_PASSWORD>`\n`ir`\n`Server B`\n`198.51.100.10`\n`2244`\n`<SSH_USER>`\n`<SSH_PASSWORD>`\n`ext`\n\n👇 اطلاعات را ارسال کنید:"
    await update.callback_query.message.reply_text(txt, reply_markup=keyboard.get_cancel_markup(), parse_mode='Markdown')
    return GET_LINEAR_DATA
async def process_linear_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lines=(update.message.text or '').splitlines()
    try:
        await update.message.delete()
    except Exception:
        pass  # Chat permissions or Telegram restrictions can prevent removal.
    while lines and not lines[-1].strip(): lines.pop()
    if not lines or len(lines)%6 or len(lines)>300:
        await update.message.reply_text('❌ هر سرور باید ۶ خط داشته باشد: نام، IP، پورت SSH، کاربر، رمز، موقعیت ir یا ext. حداکثر ۵۰ سرور.')
        return GET_LINEAR_DATA
    entries=[]
    try:
        for n in range(0,len(lines),6):
            name,host,port,user,password,location=lines[n:n+6]
            if location.strip().lower() not in ('ir','ext'):
                raise ValueError('موقعیت باید ir یا ext باشد.')
            if not name.strip() or not user.strip() or not password:
                raise ValueError('نام، کاربر و رمز نباید خالی باشند.')
            entries.append({'name':name.strip(),'ip':normalize_host(host),'port':ssh_port(port.strip()),
                'username':user.strip(),'password':sec.encrypt(password),'expiry_date':None,'ws_port':int(AGENT_PORT), 'location_type':location.strip().lower()})
    except ValueError as exc:
        await update.message.reply_text('❌ ورودی نامعتبر: '+str(exc))
        return GET_LINEAR_DATA
    message=await update.message.reply_text(f'⏳ بررسی و نصب {len(entries)} سرور در پس‌زمینه شروع شد؛ پورت ایجنت {AGENT_PORT}.')
    uid=update.effective_user.id
    async def worker():
        report=[]
        from ssh_relay import eligible_relay_nodes
        for data in entries:
            nodes=await run_sync(eligible_relay_nodes,db,SUPER_ADMIN_ID,exclude_ip=data['ip'])
            result=await run_sync(ServerMonitor.check_ssh_connection,data['ip'],data['port'],data['username'],sec.decrypt(data['password']),nodes)
            if result.get('status')!='Online':
                report.append(f'❌ {data["name"]}: {result.get("error")}')
                if str(result.get('error','')).startswith('HOST_KEY_UNKNOWN'):
                    report.append('برای تأیید مستقل اثرانگشت این سرور از افزودن مرحله‌به‌مرحله استفاده کنید.')
                continue
            sid=await run_sync(db.add_server,uid,0,data,SUPER_ADMIN_ID)
            if not isinstance(sid,int) or sid<=0:
                detail = (await _server_quota_message(uid) or 'سقف ظرفیت در زمان ثبت تکمیل شده است') if sid==-1 else ('اشتراک مالک فضای کاری فعال نیست' if sid==-4 else 'ثبت انجام نشد؛ نام تکراری یا اطلاعات نامعتبر.')
                report.append(f'❌ {data["name"]}: {detail}')
                continue
            saved=await run_sync(db.get_server_for_user,sid,uid,SUPER_ADMIN_ID)
            status=await context.bot.send_message(update.effective_chat.id,f'⏳ نصب ایجنت {data["name"]} روی {AGENT_PORT}')
            await _install_saved_server(context,uid,dict(saved),status)
            report.append(f'✅ {data["name"]}: سرور ثبت شد؛ نتیجهٔ ایجنت جدا ارسال شد.')
        for start_at in range(0,len(report),12):
            await context.bot.send_message(update.effective_chat.id,'\n'.join(report[start_at:start_at+12])[:3900])
        await message.edit_text('✅ پردازش افزودن گروهی پایان یافت.')
    spawn_background(context,worker(),name=f'bulk-add-{uid}')
    return ConversationHandler.END
async def get_srv_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['srv'] = {'name': update.message.text}
    await update.message.reply_text("🌐 **مرحله ۲ از ۷ | آدرس سرور**\n\nIP یا دامنه سرور را وارد کنید. مثال مستندات: `203.0.113.10`", reply_markup=keyboard.get_cancel_markup(),
                                    parse_mode='Markdown')
    return GET_IP


async def get_srv_ip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        context.user_data['srv']['ip'] = normalize_host(update.message.text)
    except ValueError:
        await update.message.reply_text('❌ آدرس IP یا نام میزبان معتبر وارد کنید؛ بدون http و پورت.')
        return GET_IP
    await update.message.reply_text("🔌 **مرحله ۳ از ۷ | پورت SSH**\n\nپورت اتصال SSH را وارد کنید (معمولاً 22).", reply_markup=keyboard.get_cancel_markup(),
                                    parse_mode='Markdown')
    return GET_PORT


async def get_srv_port(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        context.user_data['srv']['port'] = ssh_port(update.message.text)
    except Exception:
        await update.message.reply_text("❌ فقط عدد وارد کنید.")
        return GET_PORT
    await update.message.reply_text("👤 **مرحله ۴ از ۷ | نام کاربری**\n\nنام کاربری SSH را وارد کنید؛ مثلاً root.", reply_markup=keyboard.get_cancel_markup(),
                                    parse_mode='Markdown')
    return GET_USER


async def get_srv_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['srv']['username'] = update.message.text.strip()
    await update.message.reply_text("🔑 **مرحله ۵ از ۷ | رمز عبور**\n\nرمز SSH را وارد کنید. ربات تلاش می‌کند پیام رمز را پاک کند.", reply_markup=keyboard.get_cancel_markup(),
                                    parse_mode='Markdown')
    return GET_PASS


async def get_srv_pass(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['srv']['password'] = sec.encrypt(update.message.text)
    try:
        await update.message.delete()
    except Exception:
        pass  # Telegram may not permit deletion; warn users not to reuse SSH passwords.
    # تایید پورت وب‌سوکت از روی کانفیگ (قبل از ادامه)
    await update.message.reply_text(
        f"🔌 **مرحله ۶ از ۷ | پورت ایجنت**\n\n"
        f"پورت ایجنت طبق تنظیمات سیستم: `{AGENT_PORT}`\n"
        "آیا این پورت روی سرور باز و آزاد است؟\n\n"
        "(بدون تایید، فرآیند افزودن ادامه پیدا نمی‌کند)",
        reply_markup=keyboard.ws_port_confirm_kb(),
        parse_mode='Markdown'
    )
    return CONFIRM_WS_PORT


async def confirm_ws_port(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Confirm default WS port or ask for a custom one."""
    query = update.callback_query
    await safe_answer(query, )

    data = query.data
    if data == "ws_port_ok":
        context.user_data['srv']['ws_port'] = int(AGENT_PORT)
        await query.edit_message_text(
            f"✅ پورت پیش‌فرض انتخاب شد: {int(AGENT_PORT)}\n\n📅 حالا تعداد روز تا انقضا را وارد کنید (مثلاً 30؛ برای نامحدود 0):"
        )
        return GET_EXPIRY

    # ws_port_no => custom port
    await query.edit_message_text(
        "🔧 لطفاً پورت WebSocket ایجنت را وارد کنید (مثلاً 8081).\n"
        "⚠️ این پورت باید روی همه سرورها آزاد باشد و در فایروال مسدود نشده باشد."
    )
    return GET_CUSTOM_WS_PORT




async def get_srv_expiry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        days = int(update.message.text)
        if days > 0:
            expiry_dt = (datetime.now() + timedelta(days=days)).strftime('%Y-%m-%d')
            context.user_data['srv']['expiry_date'] = expiry_dt
            msg = f"✅ تاریخ انقضا تنظیم شد: {days} روز دیگر."
        else:
            context.user_data['srv']['expiry_date'] = None
            msg = "♾ سرور به عنوان نامحدود ثبت شد."
    except Exception:
        await update.message.reply_text("❌ لطفاً فقط عدد وارد کنید (مثلا 30).")
        return GET_EXPIRY

    await update.message.reply_text(
        f"{msg}\n\n🌍 **موقعیت سرور را انتخاب کنید.**\nاین مرحله اجباری است.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton('🇮🇷 داخل ایران',callback_data='srv_location_ir'),
             InlineKeyboardButton('🌐 خارج از ایران',callback_data='srv_location_ext')],
            [InlineKeyboardButton('🔙 انصراف',callback_data='cancel_flow')]
        ]),parse_mode='Markdown')
    return GET_LOCATION


async def select_server_location(update: Update,context: ContextTypes.DEFAULT_TYPE):
    query=update.callback_query
    await safe_answer(query, )
    location=query.data.removeprefix('srv_location_')
    if location not in ('ir','ext') or not context.user_data.get('srv'):
        await query.edit_message_text('❌ موقعیت نامعتبر است؛ افزودن را از ابتدا شروع کنید.')
        return ConversationHandler.END
    context.user_data['srv']['location_type']=location
    groups=await get_group_keyboard(update.effective_user.id)
    await query.edit_message_text('📂 **حالا پوشه سرور را انتخاب کنید:**',
        reply_markup=InlineKeyboardMarkup(groups),parse_mode='Markdown')
    return SELECT_GROUP


async def get_group_keyboard(uid):
    groups = db.get_user_groups(uid)
    return keyboard.select_group_kb(groups)


async def select_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query.data == 'cancel_flow':
        return await cancel_handler_func(update, context)
    await safe_answer(update.callback_query, )
    try:
        context.user_data['srv_group_id'] = int(update.callback_query.data)
    except ValueError:
        await update.effective_message.reply_text('❌ پوشه نامعتبر است.')
        return ConversationHandler.END
    return await _complete_server_add(update, context)

async def list_groups_for_servers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await safe_answer(update.callback_query, )
    except Exception:
        pass
    groups = db.get_user_groups(update.effective_user.id)
    
    # استفاده از ماژول کیبورد
    reply_markup = keyboard.group_selection_kb(groups)
    
    await safe_edit_message(update, "🗂 **پوشه مورد نظر را انتخاب کنید:**", reply_markup=reply_markup)


async def show_servers(update: Update, context: ContextTypes.DEFAULT_TYPE, scope=None):
    try:
        await safe_answer(update.callback_query, )
    except Exception:
        pass
    uid, data = update.effective_user.id, scope or update.callback_query.data
    # Scope is the exact callback for this listing; do not guess from the next screen.
    # ذخیره اسکوپ نمایش برای عملیات‌های بعدی مثل حذف دسته‌جمعی
    context.user_data['last_server_list_scope'] = data

    servers = db.get_all_user_servers(uid) if data == 'list_all' else db.get_servers_by_group(uid, int(
        data.split('_')[1]))
    if not servers:
        context.user_data['last_server_list_ids'] = []
        await safe_edit_message(update, "📂 **این بخش هنوز سروری ندارد.**\nاز قسمت افزودن سرور، یک سرور اضافه کنید.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به گروه‌ها", callback_data="list_groups_for_servers")]]))
        return

    # ذخیره شناسه‌ها برای عملیات‌های بعدی
    context.user_data['last_server_list_ids'] = [s['id'] for s in servers]

    reply_markup = keyboard.server_list_kb(servers)
    
    await safe_edit_message(update, "🖥 **لیست سرورها:**", reply_markup=reply_markup)


# ==============================================================================
# 🗑 MULTI-DELETE (حذف دسته‌جمعی سرورها)
# ==============================================================================

def _build_multidel_kb(servers, selected_ids):
    kb = []
    for s in servers:
        checked = "✅" if s['id'] in selected_ids else "⬜️"
        kb.append([InlineKeyboardButton(f"{checked} {s['name']}  |  {s['ip']}", callback_data=f"srv_multidel_toggle_{s['id']}")])
    kb.append([InlineKeyboardButton("🗑 تایید حذف", callback_data='srv_multidel_confirm')])
    kb.append([InlineKeyboardButton("🔙 انصراف", callback_data='srv_multidel_cancel')])
    return InlineKeyboardMarkup(kb)


async def srv_multidel_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """شروع حذف دسته‌جمعی از لیست فعلی."""
    try:
        await safe_answer(update.callback_query, )
    except Exception:
        pass

    uid = update.effective_user.id
    # اگر لیست قبلی در user_data نیست، از همه سرورها استفاده می‌کنیم
    scope = context.user_data.get('last_server_list_scope', 'list_all')
    if scope == 'list_all':
        servers = db.get_all_user_servers(uid)
    else:
        try:
            gid = int(str(scope).split('_')[1])
        except Exception:
            gid = 0
        servers = db.get_servers_by_group(uid, gid)

    if not servers:
        try:
            await safe_answer(update.callback_query, "⚠️ لیستی برای حذف وجود ندارد", show_alert=True)
        except Exception:
            pass
        return

    context.user_data['multidel_selected'] = set()
    context.user_data['multidel_scope'] = scope
    await safe_edit_message(
        update,
        "🗑 **حذف دسته‌جمعی**\n\n"
        "روی سرورها تپ کنید تا انتخاب شوند، سپس \"تایید حذف\" را بزنید.",
        reply_markup=_build_multidel_kb(servers, context.user_data['multidel_selected']),
    )


async def srv_multidel_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        await safe_answer(q, )
    except Exception:
        pass
    uid = update.effective_user.id
    try:
        sid = int(q.data.split('_')[-1])
    except Exception:
        return

    selected = context.user_data.get('multidel_selected')
    if not isinstance(selected, set):
        selected = set()
    if sid in selected:
        selected.remove(sid)
    else:
        selected.add(sid)
    context.user_data['multidel_selected'] = selected

    scope = context.user_data.get('multidel_scope', 'list_all')
    if scope == 'list_all':
        servers = db.get_all_user_servers(uid)
    else:
        try:
            gid = int(str(scope).split('_')[1])
        except Exception:
            gid = 0
        servers = db.get_servers_by_group(uid, gid)

    await safe_edit_message(
        update,
        "🗑 **حذف دسته‌جمعی**\n\n"
        "روی سرورها تپ کنید تا انتخاب شوند، سپس \"تایید حذف\" را بزنید.",
        reply_markup=_build_multidel_kb(servers, selected),
    )


async def srv_multidel_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        await safe_answer(q, )
    except Exception:
        pass
    uid = update.effective_user.id
    selected = context.user_data.get('multidel_selected')
    if not selected:
        try:
            await safe_answer(q, "هیچ موردی انتخاب نشده", show_alert=True)
        except Exception:
            pass
        return

    # حذف
    deleted = 0
    for sid in list(selected):
        try:
            if await run_sync(db.delete_server,int(sid),uid):
                deleted += 1
        except Exception as exc:
            logger.warning('bulk_delete server=%s error=%s',sid,type(exc).__name__)

    context.user_data.pop('multidel_selected', None)
    scope = context.user_data.pop('multidel_scope', 'list_all')
    try:
        await safe_answer(q, f"حذف موفق {deleted} از {len(selected)}", show_alert=True)
    except Exception:
        pass

    # بازگشت به لیست همان اسکوپ
    await show_servers(update, context, scope=scope)


async def srv_multidel_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await safe_answer(update.callback_query, "انصراف")
    except Exception:
        pass
    scope = context.user_data.pop('multidel_scope', None) or context.user_data.get('last_server_list_scope', 'list_all')
    await show_servers(update, context, scope=scope)
# ==============================================================================
# 📊 MONITORING & SERVER ACTIONS
# ==============================================================================
async def dashboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await status_dashboard(update, context)

async def status_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """داشبورد اصلی با رابط کاربری گرافیکی و تفکیک شده"""
    if update.callback_query:
        try: await safe_answer(update.callback_query, )
        except Exception: pass
    
    user = update.effective_user
    j_date = get_jalali_str()
    
    txt = (
        f"📊 **داشبورد مدیریتی سونار**\n"
        f"👤 کاربر: {user.full_name}\n"
        f"📅 تاریخ: `{j_date}`\n"
        f"➖➖➖➖➖➖➖➖➖➖\n"
        f"یکی از بخش‌های زیر را برای مشاهده وضعیت انتخاب کنید:"
    )
    
    # استفاده از ماژول کیبورد
    reply_markup = keyboard.dashboard_main_kb()
    
    await safe_edit_message(update, txt, reply_markup=reply_markup)

# این تابع جدید برای نمایش وضعیت سرورهاست (جایگزین لاجیک قبلی در داشبورد)
async def show_server_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = update.effective_user.id
    
    # 1. ارسال پیام انتظار
    msg = await safe_edit_message(update, "🔄 **در حال دریافت وضعیت تمام سرورها...**\n(این عملیات در پس‌زمینه انجام می‌شود)")
    if not msg and query: msg = query.message

    # 2. تعریف ورکر پس‌زمینه
    async def background_stats_worker():
        async with GLOBAL_SEMAPHORE: # رعایت صف ۵۰ تایی
            try:
                servers = db.get_all_user_servers(uid)
                if not servers:
                    await msg.edit_text("❌ سروری یافت نشد.", reply_markup=keyboard.dashboard_main_kb())
                    return

                loop = asyncio.get_running_loop()
                tasks = []
                # ساخت تسک‌ها برای هر سرور (اجرای واقعی همزمان)
                for s in servers:
                    if s['is_active']:
                        tasks.append(
                            StatsManager.check_full_stats(
                                s['ip'], s['port'], s['username'], sec.decrypt(s['password']), ws_port=s.get('ws_port')
                            )
                        )
                    else:
                        # سرور غیرفعال
                        tasks.append(asyncio.sleep(0, result={'status': 'Disabled'}))
                
                # اجرای همزمان همه چک‌ها
                results = await asyncio.gather(*tasks, return_exceptions=True)
                
                # ساخت متن گزارش
                txt = f"🖥 **وضعیت سرورهای شما**\n➖➖➖➖➖➖➖➖➖➖\n\n"
                for i, final_res in enumerate(results):
                    srv = servers[i]
                    if isinstance(final_res, Exception):
                        txt += f"🔴 **{srv['name']}** | Error\n"
                        continue
                    if final_res.get('status') == 'Online':
                        txt += f"🟢 **{srv['name']}** | CPU: {final_res.get('cpu', 0)}%\n"
                    elif final_res.get('status') == 'Disabled':
                        txt += f"⚪️ **{srv['name']}** | Disabled\n"
                    else:
                        txt += f"🔴 **{srv['name']}** | Offline\n"

                reply_markup = keyboard.server_stats_kb()
                await msg.edit_text(txt, reply_markup=reply_markup, parse_mode='Markdown')

            except Exception as e:
                try: await msg.edit_text(f"❌ خطا: {e}")
                except Exception: pass

    # 3. اجرا در پس‌زمینه
    spawn_background(context, background_stats_worker())

async def server_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, custom_sid=None):
    """نمایش جزئیات سرور (نسخه کاملاً غیرهمگام - Non-Blocking)"""

    query = update.callback_query if update.callback_query else None
    if query:
        try:
            await safe_answer(query, )
        except Exception:
            pass

    # ✅ اولویت قطعی با custom_sid
    sid = custom_sid
    if sid is None and query:
        parts = str(query.data).split('_')
        sid = None
        for p in parts:
            if str(p).isdigit():
                sid = int(p)
                break

    if sid is None:
        return

    # ✅ اطمینان از int بودن
    try:
        sid = int(sid)
    except Exception:
        if query:
            await query.message.reply_text("❌ شناسه سرور نامعتبر است.")
        return


    # 2. بارگذاری اطلاعات سرور + پیام اولیه
    srv = await run_sync(db.get_server_for_user, sid, update.effective_user.id, SUPER_ADMIN_ID)
    if not srv:
        await safe_edit_message(update, f"❌ سرور با ID={sid} پیدا نشد")
        return

    msg = await safe_edit_message(update, "⏳ در حال دریافت اطلاعات از Agent (WebSocket)...")

    # 3. تعریف تابع پردازش سنگین (Worker)
    async def heavy_process_task():
        async with GLOBAL_SEMAPHORE:
            try:
                res = await StatsManager.check_full_stats(srv['ip'],srv['port'],srv['username'],sec.decrypt(srv['password']),ws_port=srv.get('ws_port'))
                
                # ✅ اصلاح: محاسبه هوشمند آپتایم (اگر ایجنت قدیمی بود)
                uptime = res.get('uptime_str')
                if not uptime and res.get('uptime_sec'):
                    # تبدیل ثانیه به فرمت خوانا
                    uptime = str(timedelta(seconds=int(res['uptime_sec'])))
                if not uptime:
                    uptime = "⚠️ نامعلوم (نیاز به آپدیت ایجنت)"

                profile=await run_sync(getattr(db,"get_effective_user",db.get_user),update.effective_user.id)
                scope = context.user_data.get('last_server_list_scope', 'list_all')
                return_to = scope if (scope == 'list_all' or str(scope).startswith('listsrv_')) else 'list_groups_for_servers'
                reply_markup = keyboard.server_detail_kb(sid,srv['ip'],has_premium(profile,update.effective_user.id,SUPER_ADMIN_ID),back_callback=return_to)

                if res.get('status') == 'Online':
                    db.update_status(sid, "Online")
                    
                    # رند کردن اعداد
                    cpu_val = round(res.get('cpu', 0), 1)
                    ram_val = round(res.get('ram', 0), 1)
                    
                    cpu_emoji = "🟢" if cpu_val < 50 else "🔴"
                    txt = (
                        f"🟢 **{srv['name']}** `[Online]`\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"🌐 IP: `{srv['ip']}`\n"
                        f"📊 CPU: {cpu_emoji} `{cpu_val}%`\n"
                        f"💾 RAM: `{ram_val}%`\n"
                        f"🔌 Uptime: `{uptime}`\n"
                        f"📡 Agent: {res.get('agent_status','Unknown')} | دریافت از {res.get('transport','?')}\n"
                    )
                else:
                    err = str(res.get('error', 'Connect Fail'))
                    # اگر احراز هویت اشتباه باشد، وضعیت جداگانه ثبت شود
                    if err.lower().find('auth') != -1:
                        db.update_status(sid, "Auth Failed")
                        label, marker = "🔐", "Auth Failed"
                    elif err.startswith(('SSH_TIMEOUT', 'SSH_PORT_UNREACHABLE',
                                         'SSH_CONNECTION_REFUSED', 'SSH_CONNECTION_FAILED',
                                         'SSH_DNS_FAILED')):
                        # An unresponsive SSH endpoint does not prove the VPS is down.
                        db.update_status(sid, "Unknown")
                        label, marker = "🟠", "SSH Unreachable"
                    else:
                        db.update_status(sid, "Offline")
                        label, marker = "🔴", "Offline"
                    db.update_server_error(sid, err)
                    txt = (f"{label} **{srv['name']}** `[{marker}]`\n❌ خطا: `{err}`"
                           + ("\nℹ️ دسترسی SSH ممکن است از مسیر سرور مرکزی مسدود باشد؛ خاموشی سرور تأیید نشده است."
                              if marker == "SSH Unreachable" else ""))

                try: await msg.edit_text(txt, reply_markup=reply_markup, parse_mode='Markdown')
                except Exception: await context.bot.send_message(chat_id=update.effective_chat.id, text=txt, reply_markup=reply_markup, parse_mode='Markdown')

            except Exception as e:
                logger.error(f"Task Error: {e}")
                try: await msg.edit_text(f"❌ خطا: {e}")
                except Exception: pass

    # 4. اجرا در پس‌زمینه (Non-Blocking)
    spawn_background(context, heavy_process_task())

async def server_actions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from report_delivery import deliver_plain_report, reply_plain
    data = update.callback_query.data
    try:
        act, sid, argument = parse_server_action(data)
    except ValueError:
        await safe_answer(update.callback_query, '❌ عملیات نامعتبر است.',show_alert=True)
        return
    uid = update.effective_user.id
    srv = await run_sync(db.get_server_for_user, sid, uid, SUPER_ADMIN_ID)
    if not srv:
        await safe_answer(update.callback_query, '⛔ سرور یافت نشد یا متعلق به شما نیست.',show_alert=True)
        return
    parts = data.split('_')
    user = await run_sync(getattr(db,"get_effective_user",db.get_user),uid)
    is_premium = has_premium(user, uid, SUPER_ADMIN_ID)

    LOCKED_FEATURES = ['installscript']

    if act in LOCKED_FEATURES and not is_premium:
        try:
            await safe_answer(update.callback_query, "🔒 این قابلیت مخصوص کاربران پریمیوم است!", show_alert=True)
        except Exception:
            pass
        return

    if act in ('fullreport','datacenter','checkhost','ipreputation'):
        from ip_reputation import lookup_routed_ip, format_reputation
        await safe_answer(update.callback_query, 'در حال استعلام از API خارجی…')
        message = update.callback_query.message
        wait_msg = await reply_plain(message,'⏳ در حال تحلیل چندمنبعی IP؛ فقط IP عمومی به سرویس‌های فعال ارسال می‌شود. پارس‌ابر فقط شماره AS را دریافت می‌کند. فهرست Tor به‌صورت محلی مقایسه می‌شود.' if act=='ipreputation' else '⏳ در حال استعلام؛ تنها آدرس عمومی سرور به سرویس خارجی ارسال می‌شود.',operation=act)
        loop = asyncio.get_running_loop()
        try:
            if act == 'fullreport':
                # Independent providers: failure of one must not suppress the other.
                task_dc = loop.run_in_executor(EXECUTOR, StatsManager.get_datacenter_info, srv['ip'])
                task_ch = loop.run_in_executor(EXECUTOR, StatsManager.check_host_api, srv['ip'])
                dc, ch = await asyncio.gather(task_dc, task_ch, return_exceptions=True)
                dc_ok, dc_data = dc if isinstance(dc,tuple) else (False,'نامشخص')
                ch_ok, ch_data = ch if isinstance(ch,tuple) else (False,'نامشخص')
                infra = (f"شبکه: {dc_data['isp']} | کشور: {dc_data['country_name']} | منبع: ProxyCheck.io"
                         if dc_ok else 'اطلاعات شبکه: نامشخص')
                ping = StatsManager.format_full_global_results(ch_data) if ch_ok else f'Check-Host: {ch_data}'
                report = f"📊 گزارش جامع سرور: {srv['name']}\n{get_jalali_str()}\n{infra}\n\n{ping}"
            elif act == 'datacenter':
                ok, data = await loop.run_in_executor(EXECUTOR, StatsManager.get_datacenter_info, srv['ip'])
                report = (f"🏢 اطلاعات شبکه (ProxyCheck.io)\nIP: {data['ip']}\nکشور: {data['country_name']} ({data['country_code2']})\nارائه‌دهنده: {data['isp']}"
                          if ok else f'اطلاعات شبکه: {data}')
            elif act == 'checkhost':
                # Never trust a legacy callback argument as the actual target.
                ok, data = await loop.run_in_executor(EXECUTOR, StatsManager.check_host_api, srv['ip'])
                report = StatsManager.format_check_host_results(data) if ok else f'Check-Host: {data}'
            else:
                report = format_reputation(await loop.run_in_executor(EXECUTOR, lookup_routed_ip, srv['ip']))
        except Exception as exc:
            logger.warning('External server report failed: %s',type(exc).__name__)
            report = 'استعلام ناموفق بود؛ نتیجه نامشخص است. دوباره تلاش کنید.'
        await deliver_plain_report(message,report,progress=wait_msg,operation=act)
        return

    if act == 'del':
        try:
            removed=await run_sync(db.delete_server,sid,update.effective_user.id)
        except Exception as exc:
            logger.warning('server_delete server=%s error=%s',sid,type(exc).__name__)
            await update.effective_message.reply_text('نصب Agent در حال اجراست. بعد از پایان نصب دوباره تلاش کنید.'
                if getattr(exc,'pgcode',None)=='55006' else 'حذف سرور تأیید نشد. فهرست را تازه کنید.')
            return
        if not removed:
            await update.effective_message.reply_text('سرور دیگر در این فضای کاری موجود نیست.')
            return
        try:
            await safe_answer(update.callback_query, "✅ سرور با موفقیت حذف شد.")
        except Exception:
            pass
        await list_groups_for_servers(update, context)
        return

    if srv['password']:
        real_pass = sec.decrypt(srv['password'])
    else:
        real_pass = ""

    loop = asyncio.get_running_loop()

    if act == 'reboot':
        try:
            await safe_answer(update.callback_query, "⚠️ دستور ریبوت ارسال شد.")
        except Exception:
            pass
        # عملیات اجرایی در پس‌زمینه (بدون بلاک کردن ربات)
        async def do_reboot():
            try:
                await ServerMonitor.run_remote_command(
                    srv['ip'], srv['port'], srv['username'], real_pass, "reboot", timeout=20
                )
            except Exception as e:
                logger.error(f"Reboot Error: {e}")

        spawn_background(context, do_reboot(),name=act,update=update)
    elif act == 'editexpiry':
        await edit_expiry_start(update, context)

    elif act == 'chart':
        message=update.callback_query.message
        if await reply_plain(message,"📊 در حال ترسیم نمودار...",operation=act) is None:return
        stats = await loop.run_in_executor(EXECUTOR, db.get_server_stats, sid)
        if not stats:
            await reply_plain(message,"❌ داده‌ای برای رسم نمودار موجود نیست.",operation=act)
            return
        
        # تولید نمودار نیازی به وب‌سوکت ندارد، پس در Executor اجرا می‌شود
        photo = await loop.run_in_executor(EXECUTOR, StatsManager.generate_plot, srv['name'], stats)
        if photo:
            from telegram_safety import BadRequest, NetworkError, bad_request_code
            try:
                await message.reply_photo(photo=photo,caption=f"📊 مصرف منابع: {srv['name'][:400]}",parse_mode=None,do_quote=False)
            except BadRequest as exc:
                logger.warning("Chart delivery rejected; reason=%s",bad_request_code(exc))
                await reply_plain(message,"❌ تلگرام تصویر نمودار را نپذیرفت.",operation=act)
            except NetworkError:
                logger.warning("Chart delivery unconfirmed; no resend")
        else:
            await reply_plain(message,"❌ خطا در تولید تصویر نمودار.",operation=act)

    elif act == 'speedtest':
        message=update.callback_query.message
        if await reply_plain(message,"🚀 تست سرعت آغاز شد… نتیجه پس از پایان ارسال می‌شود.",operation=act) is None:return
        
        # ✅ اصلاح شده: استفاده از Async Wrapper برای وب‌سوکت
        async def do_speedtest():
            ok, out = await ServerMonitor.run_speedtest(srv['ip'], srv['port'], srv['username'], real_pass)
            await deliver_plain_report(message,f"{'✅' if ok else '❌'} نتیجه تست سرعت:\n\n{out}",operation=act)
        
        spawn_background(context, do_speedtest(),name=act,update=update)

    elif act == 'installspeed':
        message=update.callback_query.message
        if await reply_plain(message,"📥 نصب ابزار Speedtest در پس‌زمینه آغاز شد…",operation=act) is None:return
        
        # ✅ اصلاح شده: استفاده از Async Wrapper برای وب‌سوکت
        async def do_install_speed():
            ok,out=await ServerMonitor.install_speedtest(srv['ip'], srv['port'], srv['username'], real_pass)
            await deliver_plain_report(message,("✅ نصب Speedtest انجام شد." if ok else "❌ نصب Speedtest ناموفق بود.")+"\n"+str(out),operation=act)
            
        spawn_background(context, do_install_speed(),name=act,update=update)

    elif act == 'repoupdate':
        message=update.callback_query.message
        if await reply_plain(message,"📦 آپدیت مخازن در حال انجام است… نتیجه ارسال می‌شود.",operation=act) is None:return
        
        # ✅ اصلاح شده: استفاده از Async Wrapper برای وب‌سوکت
        async def do_repo_update():
            ok, out = await ServerMonitor.repo_update(srv['ip'], srv['port'], srv['username'], real_pass)
            status = "✅" if ok else "❌"
            await deliver_plain_report(message,f"{status} نتیجه آپدیت مخازن:\n{out}",operation=act)
            
        spawn_background(context, do_repo_update(),name=act,update=update)

    elif act == 'fullupdate':
        message=update.callback_query.message
        if await reply_plain(message,"💎 آپدیت کامل سیستم آغاز شد!\n⚠️ این عملیات ممکن است ۱۰ تا ۲۰ دقیقه طول بکشد.",operation=act) is None:return
        
        # ✅ اصلاح شده: استفاده از Async Wrapper برای وب‌سوکت
        async def do_full_update():
            ok, out = await ServerMonitor.full_system_update(srv['ip'], srv['port'], srv['username'], real_pass)
            status = "✅" if ok else "❌"
            await deliver_plain_report(message,f"{status} نتیجه آپدیت کامل:\n{out}",operation=act)
            
        spawn_background(context, do_full_update(),name=act,update=update)

    elif act == 'clearcache':
        try:
            await safe_answer(update.callback_query, "🧹 کش رم پاکسازی شد.")
        except Exception:
            pass
        
        # ✅ اصلاح شده: فراخوانی مستقیم تابع Async
        await ServerMonitor.clear_cache(srv['ip'], srv['port'], srv['username'], real_pass)
        await server_detail(update, context)

    elif act == 'cleandisk':
        message=update.callback_query.message
        progress=await reply_plain(message,
            "🧹 پاکسازی دیسک آغاز شد...\n"
            "این عملیات شامل حذف:\n"
            "- پکیج‌های بلااستفاده (Autoremove)\n"
            "- کش پکیج‌ها (Apt Clean)\n"
            "- لاگ‌های قدیمی (Journalctl)\n"
            "⏳ لطفاً صبر کنید...",operation=act
        )
        if progress is None:return
        
        # ✅ اصلاح شده: فراخوانی مستقیم تابع Async و دریافت خروجی
        ok, result = await ServerMonitor.clean_disk_space(srv['ip'], srv['port'], srv['username'], real_pass)
        
        await deliver_plain_report(message,
            ("✅ پاکسازی با موفقیت انجام شد.\n💾 نتیجه: " if ok else "❌ خطا در پاکسازی:\n")+str(result),
            progress=progress,operation=act)
        await server_detail(update, context)

    elif act == 'dns':
        # استفاده از ماژول کیبورد
        reply_markup = keyboard.dns_selection_kb(sid)
        
        await safe_edit_message(update,
                                "⚙️ **تنظیم DNS سرور:**\nلطفاً پرووایدر مورد نظر را انتخاب کنید.\n(پس از انتخاب، اتصال اینترنت سرور با DNS جدید برقرار می‌شود)",
                                reply_markup=reply_markup)

    elif act == 'locked_terminal':
        try:
            await safe_answer(update.callback_query, "🔒 ترمینال مخصوص کاربران پریمیوم است.\nبرای دسترسی ارتقا دهید.",
                                               show_alert=True)
        except Exception:
            pass

    elif act in ('installscript', 'installagent'):
        await safe_answer(update.callback_query, 'نصب/تعمیر ایجنت در پس‌زمینه آغاز شد.')
        message = await reply_plain(update.effective_message,'⏳ بررسی SSH، نصب ایجنت و آزمون WSS آغاز شد.',operation=act)
        if message is None:return
        spawn_background(context, _install_saved_server(context, uid, dict(srv), message), name=f'agent-{sid}',update=update)
    elif act == 'agentlog':
        await safe_answer(update.callback_query, )
        async def show_log():
            ok, text = await run_sync(ServerMonitor._ssh_exec_sync,srv['ip'],srv['port'],srv['username'],real_pass,
                                      'journalctl -u sonar-agent -n 50 --no-pager --output=short',30)
            from logging_config import redact
            text = redact(str(text))[-3200:]
            await deliver_plain_report(update.effective_message,('📜 لاگ ایجنت:\n' if ok else '❌ دریافت لاگ ناموفق:\n')+text,operation=act)
        spawn_background(context,show_log(),name=f'agent-log-{sid}',update=update)

async def set_config_cron_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ذخیره تنظیمات زمان‌بندی کانفیگ"""
    query = update.callback_query
    minutes = query.data.split('_')[1]
    
    db.set_setting(update.effective_user.id, 'config_report_interval', minutes)
    
    msg = "✅ گزارش کانفیگ غیرفعال شد." if minutes == '0' else f"✅ تنظیم شد: هر {minutes} دقیقه."
    try: await safe_answer(query, msg, show_alert=True)
    except Exception: pass
    
    await config_cron_menu(update, context)

async def set_cron_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db.set_setting(update.effective_user.id, 'report_interval', int(update.callback_query.data.split('_')[1]) // 60)
    try:
        await safe_answer(update.callback_query, "ذخیره شد.")
    except Exception:
        pass
    await settings_cron_menu(update, context)


async def resource_settings_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """منوی تنظیم آستانه مصرف منابع"""
    uid = update.effective_user.id
    if update.callback_query:
        try:
            await safe_answer(update.callback_query, )
        except Exception:
            pass

    cpu_limit = db.get_setting(uid, 'cpu_threshold') or '80'
    ram_limit = db.get_setting(uid, 'ram_threshold') or '80'
    disk_limit = db.get_setting(uid, 'disk_threshold') or '90'

    txt = (
        "🎚 **تنظیم آستانه حساسیت (Thresholds)**\n"
        "➖➖➖➖➖➖➖➖➖➖\n"
        "اگر مصرف منابع سرور از مقادیر زیر بیشتر شود، ربات هشدار می‌دهد.\n\n"
        f"🧠 **حداکثر CPU مجاز:** `{cpu_limit}%`\n"
        f"💾 **حداکثر RAM مجاز:** `{ram_limit}%`\n"
        f"💿 **حداکثر DISK مجاز:** `{disk_limit}%`"
    )

    # استفاده از ماژول کیبورد
    reply_markup = keyboard.resource_limits_kb(cpu_limit, ram_limit, disk_limit)

    await safe_edit_message(update, txt, reply_markup=reply_markup)


async def toggle_down_alert(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db.set_setting(update.effective_user.id, 'down_alert_enabled', update.callback_query.data.split('_')[2])
    await schedules_settings_menu(update, context)


async def ask_cpu_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await safe_edit_message(update, "🧠 **حداکثر درصد مجاز CPU (0-100):**", reply_markup=keyboard.get_cancel_markup())
    return GET_CPU_LIMIT


async def save_cpu_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = int(update.message.text)
        if 0 <= val <= 100:
            db.set_setting(update.effective_user.id, 'cpu_threshold', val)
            await update.message.reply_text(f"✅ ذخیره شد: {val}%")
            await resource_settings_menu(update, context)
            return ConversationHandler.END
    except Exception:
        pass
    await update.message.reply_text("❌ عدد نامعتبر.")
    return GET_CPU_LIMIT


async def ask_ram_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await safe_edit_message(update, "💾 **حداکثر درصد مجاز RAM (0-100):**", reply_markup=keyboard.get_cancel_markup())
    return GET_RAM_LIMIT


async def save_ram_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = int(update.message.text)
        if 0 <= val <= 100:
            db.set_setting(update.effective_user.id, 'ram_threshold', val)
            await update.message.reply_text(f"✅ ذخیره شد: {val}%")
            await resource_settings_menu(update, context)
            return ConversationHandler.END
    except Exception:
        pass
    await update.message.reply_text("❌ عدد نامعتبر.")
    return GET_RAM_LIMIT


async def ask_disk_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await safe_edit_message(update, "💿 **حداکثر درصد مجاز Disk (0-100):**", reply_markup=keyboard.get_cancel_markup())
    return GET_DISK_LIMIT


async def save_disk_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        val = int(update.message.text)
        if 0 <= val <= 100:
            db.set_setting(update.effective_user.id, 'disk_threshold', val)
            await update.message.reply_text(f"✅ ذخیره شد: {val}%")
            await resource_settings_menu(update, context)
            return ConversationHandler.END
    except Exception:
        pass
    await update.message.reply_text("❌ عدد نامعتبر.")
    return GET_DISK_LIMIT


async def ask_custom_interval(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await safe_edit_message(update, "✍️ **بازه زمانی (دقیقه) را وارد کنید:**", reply_markup=keyboard.get_cancel_markup())
    return GET_CUSTOM_INTERVAL


async def set_custom_interval_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        minutes = int(update.message.text)
        if 10 <= minutes <= 1440:
            db.set_setting(update.effective_user.id, 'report_interval', minutes)
            await update.message.reply_text(f"✅ تنظیم شد: هر {minutes} دقیقه.")
            await settings_cron_menu(update, context)
            return ConversationHandler.END
    except Exception:
        pass
    await update.message.reply_text("❌ عدد نامعتبر (بین 10 تا 1440).")
    return GET_CUSTOM_INTERVAL


async def add_channel_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await safe_edit_message(
        update,
        "📝 **افزودن کانال جدید**\n\n"
        "لطفاً **آیدی عددی کانال** را ارسال کنید.\n"
        "مثال: `-100123456789`\n\n"
        "⚠️ **نکته:** ابتدا ربات را در کانال **ادمین** کنید.",
        reply_markup=keyboard.get_cancel_markup()
    )
    return GET_CHANNEL_FORWARD


async def get_channel_forward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        msg = update.message
        text = getattr(msg, 'text', '').strip()

        # اعتبارسنجی: آیدی باید با -100 شروع شود یا @ داشته باشد
        if not text or (not text.startswith('-100') and not text.startswith('@')):
            await msg.reply_text(
                "❌ **فرمت نامعتبر!**\n\n"
                "لطفاً فقط **آیدی عددی** (شروع با -100) یا **یوزرنیم** (شروع با @) بفرستید.\n"
                "مثال صحیح: `-100123456789`"
            )
            return GET_CHANNEL_FORWARD

        c_id = text
        c_name = "Channel (Manual)"

        # تلاش برای گرفتن اسم کانال جهت اطمینان
        try:
            chat = await context.bot.get_chat(c_id)
            c_name = chat.title
            c_id = str(chat.id)  # تبدیل نهایی به آیدی عددی
        except Exception as e:
            # اگر ربات ادمین نباشد یا آیدی غلط باشد
            await msg.reply_text(
                f"❌ **ربات نتوانست کانال را پیدا کند!**\n\n"
                f"1️⃣ مطمئن شوید آیدی `{text}` صحیح است.\n"
                f"2️⃣ مطمئن شوید ربات در کانال **ادمین** است.\n"
                f"خطا: {e}"
            )
            return GET_CHANNEL_FORWARD

        # Test the actual Telegram permission path before storing a broken destination.
        try:
            await context.bot.send_message(chat_id=c_id, text='✅ آزمون اتصال سونار رادار: ارسال اعلان‌ها به این مقصد فعال است.')
        except Exception:
            await msg.reply_text('❌ ربات به کانال/گروه دسترسی ارسال ندارد. آن را ادمین کنید و مجوز Post Messages بدهید؛ سپس دوباره امتحان کنید.')
            return GET_CHANNEL_FORWARD
        context.user_data['new_chan'] = {'id': c_id, 'name': c_name}

        kb = [
            [InlineKeyboardButton("🔥 فقط فشار منابع (CPU/RAM)", callback_data='type_resource')],
            [InlineKeyboardButton("🚨 فقط هشدار قطعی", callback_data='type_down'), InlineKeyboardButton("⏳ فقط انقضا", callback_data='type_expiry')],
            [InlineKeyboardButton("📊 فقط گزارشات", callback_data='type_report'), InlineKeyboardButton("✅ همه موارد", callback_data='type_all')]
        ]

        await msg.reply_text(
            f"✅ کانال **{c_name}** شناسایی شد.\n🆔 آیدی: `{c_id}`\n\n🛠 **این کانال برای دریافت چه نوع پیام‌هایی استفاده شود؟**",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return GET_CHANNEL_TYPE

    except Exception as e:
        logger.error(f"Channel Add Error: {e}")
        await msg.reply_text("❌ خطای غیرمنتظره. دوباره تلاش کنید.")
        return GET_CHANNEL_FORWARD


async def set_channel_type_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await safe_answer(query, )
    except Exception:
        pass
    usage = query.data.split('_')[1]
    cdata = context.user_data['new_chan']
    db.add_channel(update.effective_user.id, cdata['id'], cdata['name'], usage)
    await query.message.reply_text(f"✅ کانال {cdata['name']} ثبت شد.")
    await channels_menu(update, context)
    return ConversationHandler.END


async def delete_channel_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db.delete_channel(int(update.callback_query.data.split('_')[1]), update.effective_user.id)
    await channels_menu(update, context)


async def edit_expiry_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await safe_answer(query, )
    except Exception:
        pass
    sid = query.data.split('_')[2]
    context.user_data['edit_expiry_sid'] = sid
    srv = await run_sync(db.get_server_for_user, sid, update.effective_user.id, SUPER_ADMIN_ID)
    if not srv:
        await update.effective_message.reply_text('⛔ سرور متعلق به شما نیست.')
        return ConversationHandler.END
    txt = (
        f"📅 **تغییر زمان انقضای سرور: {srv['name']}**\n\n"
        f"🔢 لطفاً **تعداد روزهای باقی‌مانده** را به عدد وارد کنید.\n"
        f"مثلاً اگر عدد `30` را بفرستید، انقضا روی ۳۰ روز دیگر تنظیم می‌شود.\n\n"
        f"♾ برای **نامحدود** کردن، عدد `0` را بفرستید."
    )
    await safe_edit_message(update, txt, reply_markup=keyboard.get_cancel_markup())
    return EDIT_SERVER_EXPIRY


async def edit_expiry_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        days = int(update.message.text)
        sid = context.user_data.get('edit_expiry_sid')
        if days > 0:
            new_date = (datetime.now() + timedelta(days=days)).strftime('%Y-%m-%d')
            msg = f"✅ تاریخ انقضا با موفقیت روی **{days} روز دیگر** تنظیم شد."
        else:
            new_date = None
            msg = "✅ سرور با موفقیت **نامحدود (Lifetime)** شد."
        srv = await run_sync(db.get_server_for_user,sid,update.effective_user.id,SUPER_ADMIN_ID)
        if not srv:
            await update.message.reply_text('⛔ سرور متعلق به شما نیست.')
            return ConversationHandler.END
        await run_sync(db.update_server_expiry,sid,new_date)
        await update.message.reply_text(msg)
        await server_detail(update, context, custom_sid=sid)
        return ConversationHandler.END
    except ValueError:
        await update.message.reply_text("❌ لطفاً فقط عدد انگلیسی وارد کنید.")
        return EDIT_SERVER_EXPIRY


async def ask_terminal_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await safe_answer(query, )
    except Exception:
        pass

    sid = query.data.split('_')[2]
    srv = await run_sync(db.get_server_for_user, sid, update.effective_user.id, SUPER_ADMIN_ID)
    if not srv or not has_premium(await run_sync(getattr(db,"get_effective_user",db.get_user),update.effective_user.id),update.effective_user.id,SUPER_ADMIN_ID):
        await update.effective_message.reply_text('⛔ سرور یا مجوز ترمینال در دسترس نیست.')
        return ConversationHandler.END
    context.user_data['term_sid'] = sid

    kb = [[InlineKeyboardButton("🔙 خروج و بازگشت به پنل", callback_data='exit_terminal')]]

    txt = (
        f"📟 **ترمینال تعاملی: {srv['name']}**\n"
        f"➖➖➖➖➖➖➖➖➖➖\n"
        f"🟢 **اتصال برقرار شد.**\n"
        f"هر دستوری بنویسی اجرا میشه. برای خروج دکمه پایین رو بزن.\n\n"
        f"root@{srv['ip']}:~# _"
    )

    await query.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(kb), parse_mode='Markdown')
    return GET_REMOTE_COMMAND


async def run_terminal_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cmd = update.message.text
    if cmd.lower() in ['exit', 'quit']:
        return await close_terminal_session(update, context)

    sid = context.user_data.get('term_sid')
    srv = await run_sync(db.get_server_for_user, sid, update.effective_user.id, SUPER_ADMIN_ID) if sid else None
    if not srv or (update.effective_user.id != SUPER_ADMIN_ID and srv['owner_id'] != db.workspace_owner(update.effective_user.id)):
        await update.message.reply_text('⛔ سرور متعلق به حساب شما نیست.')
        return ConversationHandler.END

    if not has_premium(await run_sync(getattr(db,"get_effective_user",db.get_user),update.effective_user.id),update.effective_user.id,SUPER_ADMIN_ID):
        await update.message.reply_text('⛔ ترمینال برای پلن فعلی فعال نیست.')
        return ConversationHandler.END
    wait_msg = await update.message.reply_text('⏳ اجرای دستور...')

    real_pass = sec.decrypt(srv['password'])
    ok, output = await ServerMonitor.run_remote_command(srv['ip'], srv['port'], srv['username'], real_pass, cmd)

    if not output: output = "[No Output]"
    if len(output) > 3000: output = output[:3000] + "\n..."
    safe_output = html.escape(output)
    status = "✅" if ok else "❌"

    terminal_view = (
        f"<code>{html.escape(srv['username'])}@{html.escape(srv['ip'])}:~# {html.escape(cmd)}</code>\n"
        f"{status}\n"
        f"<pre language='bash'>{safe_output}</pre>"
    )

    kb = [[InlineKeyboardButton("🔙 خروج از ترمینال", callback_data='exit_terminal')]]
    await wait_msg.delete()
    try:
        await update.message.reply_text(terminal_view, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(kb))
    except Exception:
        await update.message.reply_text(f"⚠️ Raw Output:\n{output}", reply_markup=InlineKeyboardMarkup(kb))

    return GET_REMOTE_COMMAND


async def close_terminal_session(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query:
        try:
            await safe_answer(update.callback_query, )
        except Exception:
            pass
    sid = context.user_data.get('term_sid')
    await server_detail(update, context, custom_sid=sid)
    return ConversationHandler.END
# ==============================================================================
async def get_custom_ws_port(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Receive a custom WS port from user during server add flow."""
    try:
        text = (update.message.text or "").strip()
        if not text.isdigit():
            await update.message.reply_text("❌ لطفاً فقط عدد پورت را ارسال کنید (مثلاً 8081).")
            return GET_CUSTOM_WS_PORT

        port = int(text)
        if port < 1024 or port > 65535:
            await update.message.reply_text("❌ پورت نامعتبر است. عددی بین 1024 تا 65535 ارسال کنید.")
            return GET_CUSTOM_WS_PORT

        context.user_data['srv']['ws_port'] = port
        await update.message.reply_text("📅 حالا تعداد روز تا انقضا را وارد کنید (مثلاً 30؛ برای نامحدود 0):")
        return GET_EXPIRY
    except Exception as e:
        logger.error("get_custom_ws_port failed: %s", e, exc_info=True)
        await update.message.reply_text("❌ خطا در دریافت پورت. دوباره تلاش کنید.")
        return GET_CUSTOM_WS_PORT





async def _complete_server_add(update, context):
    from ssh_support import describe_ssh_error
    uid=update.effective_user.id
    data=dict(context.user_data.get('srv') or {})
    if not all(data.get(k) for k in ('name','ip','port','username','password')):
        await update.effective_message.reply_text('❌ اطلاعات افزودن سرور کامل نیست؛ دوباره شروع کنید.')
        return ConversationHandler.END
    if data.get('location_type') not in ('ir','ext'):
        await update.effective_message.reply_text('❌ موقعیت سرور (ایران/خارج) باید مشخص شود.')
        return ConversationHandler.END
    data['ws_port']=valid_agent_port(data.get('ws_port') or AGENT_PORT)
    status=await update.effective_message.reply_text('⏳ ابتدا اتصال مستقیم SSH بررسی می‌شود؛ در صورت انسداد، Agentهای ایران آزمایش می‌شوند...')
    try:
        from ssh_relay import eligible_relay_nodes
        nodes=await run_sync(eligible_relay_nodes,db,SUPER_ADMIN_ID,exclude_ip=data['ip'])
        result=await run_sync(ServerMonitor.check_ssh_connection,data['ip'],data['port'],data['username'],sec.decrypt(data['password']),nodes)
    except Exception as exc:
        logger.exception("Server-add SSH preflight failed")
        try:
            detail=describe_ssh_error(exc)
        except Exception as formatter_error:
            logger.exception("SSH preflight error formatting failed: %s", type(formatter_error).__name__)
            detail=f"SSH_CONNECTION_FAILED: {type(exc).__name__}"
        await status.edit_text(
            '❌ بررسی اتصال SSH به‌دلیل خطای داخلی متوقف شد.\n'+detail+
            '\nاطلاعات سرور ذخیره نشد؛ لاگ سرویس را برای جزئیات بررسی کنید.'
        )
        return ConversationHandler.END
    if result.get('status')!='Online':
        error=str(result.get('error','SSH_CONNECTION_FAILED'))
        if error.startswith('HOST_KEY_UNKNOWN'):
            try:
                try:
                    candidate=await run_sync(scan_host_key,data['ip'],data['port'])
                except Exception:
                    candidate=None
                    for relay in nodes:
                        try:
                            candidate=await run_sync(scan_host_key,data['ip'],data['port'],relay)
                            candidate['relay_node_id']=int(relay['id'])
                            break
                        except Exception:continue
                    if candidate is None:raise
            except Exception as exc:
                from ssh_support import describe_ssh_error
                await status.edit_text(describe_ssh_error(exc))
                return ConversationHandler.END
            context.user_data['ssh_candidate']=candidate
            await status.edit_text('🔐 کلید SSH سرور هنوز تأیید نشده است.\n'
                f'میزبان: {data["ip"]}:{data["port"]}\nاثر انگشت پیشنهادی: {candidate["fingerprint"]}\n\n'
                'از کنسول سرور یا پشتیبانی ارائه‌دهنده، اثرانگشت را مستقل بررسی کنید. '
                'اثر انگشت SHA256 تأییدشده را اینجا بفرستید؛ برای لغو /cancel بزنید.')
            return CONFIRM_SSH_HOST
        if error.startswith('AUTH_FAILED'):
            context.user_data['srv'].pop('password',None)
            context.user_data.pop('ssh_candidate',None)
            if error.startswith(('AUTH_FAILED: سرور در این مرحله','AUTH_FAILED: روش انتخابی')):
                await status.edit_text(error)
                return ConversationHandler.END
            retry = getattr(update.effective_chat,'type',None)=='private'
            await status.edit_text(
                '🔐 پاسخ SSH دریافت شد، اما ورود رد شد. نام کاربری، رمز و روش ورود مجاز را بررسی کنید.\n'
                'برای جلوگیری از قفل حساب، پس از رد ورود مسیر دیگری امتحان نشد. پینگ Check-Host احراز هویت را بررسی نمی‌کند.'
                + ('\nبرای اصلاح، ابتدا نام کاربری SSH را دوباره بفرستید یا /cancel بزنید.' if retry else ''))
            return GET_USER if retry else ConversationHandler.END
        checkhost_label='بررسی نشده'
        try:
            from network_diagnostics import checkhost_ping
            if not nodes or str(error).startswith(('SSH_TIMEOUT','SSH_PORT_UNREACHABLE','SSH_CONNECTION_FAILED')):
                ping=await run_sync(checkhost_ping,data['ip'])
                checkhost_label='✅ پاسخ پینگ از حداقل یک نقطه' if ping=='ping_reachable' else 'نامشخص (پینگ ملاک SSH نیست)'
        except Exception:checkhost_label='در دسترس نیست'
        await status.edit_text('⚠️ اتصال مدیریتی SSH برقرار نشد؛ این خطا لزوماً به معنی خاموش‌بودن سرور نیست.\n'+error+'\n🔎 Check-Host: '+checkhost_label+'\nدسترسی SSH باید از مبدأ اتصال روی پورت ثبت‌شده مجاز باشد. مسیر جایگزین فقط برای خطاهای شبکه بررسی می‌شود.')
        return ConversationHandler.END
    sid=await run_sync(db.add_server,uid,int(context.user_data.get('srv_group_id') or 0),data,SUPER_ADMIN_ID)
    if not isinstance(sid,int) or sid<=0:
        detail = (await _server_quota_message(uid) or 'سقف ظرفیت در زمان ثبت تکمیل شده است') if sid==-1 else ('اشتراک مالک فضای کاری فعال نیست' if sid==-4 else 'نام تکراری یا پوشهٔ نامعتبر را بررسی کنید.')
        await status.edit_text('❌ ثبت ناموفق: '+detail,reply_markup=keyboard.back_btn('v6_home','⬅️ منوی اصلی'))
        return ConversationHandler.END
    saved=await run_sync(db.get_server_for_user,sid,uid,SUPER_ADMIN_ID)
    saved=dict(saved)
    saved['_activate_monitor_node']=bool(data.get('_activate_monitor_node'))
    for key in ('srv','srv_group_id','ssh_candidate'):
        context.user_data.pop(key,None)
    await status.edit_text(f'✅ اتصال SSH تأیید و سرور ثبت شد.\n⏳ نصب ایجنت روی پورت {data["ws_port"]} در پس‌زمینه ادامه دارد.',
        reply_markup=keyboard.back_btn('v6_return', '⬅️ بخش سرورها'))
    spawn_background(context,_install_saved_server(context,uid,saved,status),name=f'agent-add-{sid}')
    return ConversationHandler.END


async def confirm_ssh_host_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    candidate=context.user_data.get('ssh_candidate')
    data=context.user_data.get('srv') or {}
    if not candidate:
        await update.effective_message.reply_text('❌ درخواست تأیید کلید منقضی شده؛ افزودن را دوباره شروع کنید.')
        return ConversationHandler.END
    expected=(update.message.text or '').strip()
    if not expected.isascii() or not __import__('hmac').compare_digest(expected,candidate['fingerprint']):
        await update.message.reply_text('❌ اثرانگشت مطابقت ندارد؛ کلید ثبت نشد. مقدار مستقلاً تأییدشده را بفرستید یا /cancel بزنید.')
        return CONFIRM_SSH_HOST
    try:
        from ssh_support import authenticate_candidate
        relay_node=None
        if candidate.get('relay_node_id'):
            from ssh_relay import eligible_relay_nodes
            nodes=await run_sync(eligible_relay_nodes,db,SUPER_ADMIN_ID,exclude_ip=data.get('ip'))
            relay_node=next((r for r in nodes if int(r['id'])==int(candidate['relay_node_id'])),None)
            if relay_node is None:raise PermissionError('Selected Agent no longer enrolled/healthy')
        await run_sync(authenticate_candidate,candidate,expected,data['username'],sec.decrypt(data['password']),relay_node)
        await run_sync(trust_host_key,candidate,expected)
    except Exception as exc:
        from ssh_support import describe_ssh_error
        await update.message.reply_text('❌ تأیید یا ورود SSH ناموفق بود؛ کلید ثبت نشد.\n'+describe_ssh_error(exc))
        return ConversationHandler.END
    context.user_data.pop('ssh_candidate',None)
    return await _complete_server_add(update,context)


async def _install_saved_server(context, uid, server, message):
    from report_delivery import edit_plain_status
    from logging_config import redact
    progress_lock=asyncio.Lock()
    finished=False
    async def publish_progress(text):
        async with progress_lock:
            if not finished:
                await edit_plain_status(message,text,operation='agent_progress')
    try:
        current=await run_sync(db.get_server_for_user,server['id'],uid,SUPER_ADMIN_ID)
        if not current:
            await edit_plain_status(message,'⛔ سرور حذف شده یا دسترسی تغییر کرده است.',operation='agent')
            return
        port=valid_agent_port(server.get('ws_port') or AGENT_PORT)
        loop=asyncio.get_running_loop()
        progress_stamp=[0.0]
        def progress(stage, detail):
            import time as _time
            if _time.monotonic()-progress_stamp[0]<2 and stage not in ('failed','success','fallback','transfer'):return
            progress_stamp[0]=_time.monotonic()
            asyncio.run_coroutine_threadsafe(publish_progress(f'🛰 نصب Agent | {str(server["name"])[:400]}\n🔹 {stage}: {redact(str(detail))[:210]}'),loop)
        ok,detail=await run_sync(ServerMonitor.install_agent_service,server['ip'],server['port'],server['username'],sec.decrypt(server['password']),port, progress=progress)
        if ok and server.get('_activate_monitor_node') and uid==SUPER_ADMIN_ID:
            await run_sync(db.activate_monitor_node,server['id'],uid)
        await run_sync(db.update_server_error,server['id'],'' if ok else str(detail))
        async with progress_lock:
            finished=True
            await edit_plain_status(message,('✅ نصب و اتصال ایجنت تأیید شد.\n' if ok else '⚠️ سرور ثبت شده، اما ایجنت آماده نشد.\n')+redact(str(detail))[:1600],
                operation='agent_result',reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton('🖥 جزئیات سرور',callback_data=f'detail_{server["id"]}')],
                    [InlineKeyboardButton('⬅️ بخش سرورها', callback_data='v6_return')]]))
    except asyncio.CancelledError:
        finished=True
        raise
    except Exception as exc:
        logger.error('Agent job failed server=%s type=%s',server.get('id'),type(exc).__name__)
        async with progress_lock:
            finished=True
            await edit_plain_status(message,'❌ نصب ایجنت با خطای داخلی متوقف شد؛ از جزئیات سرور دوباره نصب/رفع ایجنت را اجرا کنید.',operation='agent_error')


async def existing_ssh_host_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Confirm host identity on an existing server without recreating the row."""
    try:
        sid=int(update.callback_query.data.rsplit('_',1)[1])
    except (IndexError,ValueError):
        return ConversationHandler.END
    uid=update.effective_user.id
    saved=await run_sync(db.get_server_for_user,sid,uid,SUPER_ADMIN_ID)
    if not saved:
        await safe_answer(update.callback_query, 'دسترسی به این سرور وجود ندارد.',show_alert=True)
        return ConversationHandler.END
    await safe_answer(update.callback_query, )
    await update.effective_message.reply_text('در حال خواندن کلید SSH از مسیر مرکزی و در صورت لزوم Agent مجاز…')
    try:
        from server_onboarding import probe_saved_server
        result=await run_sync(probe_saved_server,db,SUPER_ADMIN_ID,saved)
    except Exception as exc:
        from ssh_support import describe_ssh_error
        await update.effective_message.reply_text('❌ بررسی کلید SSH ناموفق بود: '+describe_ssh_error(exc))
        return ConversationHandler.END
    context.user_data['existing_ssh_approval']={'sid':sid,'fingerprint':result['fingerprint']}
    await update.effective_message.reply_text(
        f'🔐 سرور موجود: {saved["name"]} ({saved["ip"]}:{saved["port"]})\n'
        f'نوع کلید: {result["key_type"]}\n'
        f'اثر انگشت پیشنهادی: {result["fingerprint"]}\n\n'
        'اثر انگشت را مستقل از کنسول سرور یا ارائه‌دهنده بررسی کنید؛ سپس مقدار صحیح را بفرستید. '
        'کلید خودکار تأیید نمی‌شود. برای لغو /cancel بفرستید.')
    return CONFIRM_EXISTING_SSH_HOST


async def existing_ssh_host_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from hmac import compare_digest
    approved=context.user_data.get('existing_ssh_approval') or {}
    sid=approved.get('sid')
    if not sid:
        await update.effective_message.reply_text('درخواست منقضی شده است؛ از جزئیات سرور دوباره اقدام کنید.')
        return ConversationHandler.END
    expected=(update.effective_message.text or '').strip()
    if not expected.isascii() or not compare_digest(expected,approved['fingerprint']):
        await update.effective_message.reply_text('❌ اثر انگشت مطابقت ندارد. از کنسول سرور بررسی و مجدداً ارسال کنید، یا /cancel بزنید.')
        return CONFIRM_EXISTING_SSH_HOST
    try:
        saved=await run_sync(db.get_server_for_user,sid,update.effective_user.id,SUPER_ADMIN_ID)
        if not saved:raise PermissionError('Server no longer authorized')
        from server_onboarding import confirm_saved_server
        path=await run_sync(confirm_saved_server,db,SUPER_ADMIN_ID,saved,expected)
    except Exception as exc:
        from ssh_support import describe_ssh_error
        context.user_data.pop('existing_ssh_approval',None)
        await update.effective_message.reply_text('❌ تأیید SSH ناموفق بود؛ کلید جدید ثبت نشد.\n'+describe_ssh_error(exc))
        return ConversationHandler.END
    context.user_data.pop('existing_ssh_approval',None)
    await update.effective_message.reply_text(
        f'✅ کلید SSH سرور #{sid} تأیید و ذخیره شد. مسیر: '+('Agent' if path['route']=='agent' else 'مرکزی')+
        '. اطلاعات سرور موجود و تنظیمات آن تغییر نکردند.',
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('بازگشت به سرور',callback_data=f'detail_{sid}')]]))
    return ConversationHandler.END
