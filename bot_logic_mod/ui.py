"""
Auto-split module from original bot_logic.py
Section: ui
"""

from bot_logic_mod.base import *  # noqa

# 🎮 UI HELPERS & GENERAL HANDLERS
# ==============================================================================
async def safe_edit_message(update: Update, text, reply_markup=None, parse_mode='Markdown'):
    """Safely edit a callback message or reply to a message.

    Returns:
        telegram.Message | None
    """
    from telegram.error import NetworkError
    try:
        if update.callback_query:
            # اگر متن/کیبورد تغییر نکرده باشد، تلگرام BadRequest می‌دهد.
            return await update.callback_query.edit_message_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
        if update.message:
            return await update.message.reply_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
    except BadRequest as e:
        # اگر ارور این بود که "Message is not modified"، نادیده بگیر
        if "Message is not modified" in str(e):
            return update.callback_query.message if update.callback_query else None
        logger.error("Message edit failed: %s",type(e).__name__)
        try:
            if update.callback_query:
                return await update.callback_query.edit_message_text(text=text,reply_markup=reply_markup,parse_mode=None)
            if update.message:
                return await update.message.reply_text(text,reply_markup=reply_markup,parse_mode=None)
        except Exception:
            pass
    except NetworkError as e:
        # Editing a known message is idempotent; sending a new message is not.
        if update.callback_query:
            try:
                return await update.callback_query.edit_message_text(text=text,reply_markup=reply_markup,parse_mode=parse_mode)
            except BadRequest as retry_error:
                if 'message is not modified' in str(retry_error).lower():return update.callback_query.message
            except Exception:
                pass
        logger.warning("Telegram UI delivery unconfirmed: %s",type(e).__name__)
    except Exception as e:
        logger.error("General Edit Error: %s",type(e).__name__)
    return None


async def cancel_handler_func(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query:
        try:
            await safe_callback_answer(update.callback_query, )
        except Exception:
            pass
    # Preserve category/list navigation, but wipe transient flow data (SSH
    # credentials and partially entered authentication/payment fields included).
    transient = ('srv', 'srv_group_id', 'ssh_candidate', 'temp_link',
                 'temp_sub_link', 'new_chan', 'iran_ip', 'iran_name',
                 'iran_port', 'iran_user', 'iran_pass', 'new_pay_addr',
                 'new_pay_net', 'new_pay_type', 'current_pay_id',
                 'selected_plan', 'temp_reboot_time', 'term_sid',
                 'edit_expiry_sid', 'new_uid', 'target_uid',
                 'agent_install_targets')
    for key in transient:
        context.user_data.pop(key, None)
    await safe_edit_message(update, '🚫 **عملیات لغو شد.**\nمی‌توانید به بخش قبلی بازگردید.',
        reply_markup=keyboard.back_btn('v6_return', '⬅️ بازگشت به بخش قبلی'))
    return ConversationHandler.END


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    from logging_config import redact
    from telegram.error import NetworkError
    from telegram_safety import bad_request_code, EXPECTED_DELIVERY_REJECTIONS
    error=context.error
    # Telegram frequently expires callback query IDs when a busy event loop delays
    # an acknowledgement. These are expected transport/UI races, not application
    # crashes; do not send duplicate admin alerts for them.
    reason=None
    if isinstance(error, BadRequest):
        reason=bad_request_code(error)
    # No update/message text, callback payload, command, credentials or locals are serialized.
    frames=traceback.extract_tb(error.__traceback__) if error and error.__traceback__ else []
    if isinstance(error, NetworkError) and not isinstance(error, BadRequest):
        if update is None and any(frame.name == 'get_updates' for frame in frames):
            logger.warning('Telegram polling transport failed (%s); polling will retry',type(error).__name__)
        else:
            # A timed-out send may already have reached Telegram. Do not send
            # a second failure alert over the same failing transport or replay it.
            logger.warning('Telegram delivery/transport unconfirmed (%s); no blind resend',type(error).__name__)
        return
    location=' → '.join(f'{os.path.basename(f.filename)}:{f.lineno}:{f.name}' for f in frames[-8:])
    uid=getattr(getattr(update,'effective_user',None),'id',None)
    # Include the last app-owned frame, not only Telegram internals.
    app_frames=[f for f in frames if '/bot_logic_mod/' in f.filename.replace('\\','/') or
                os.path.basename(f.filename) in ('cronjobs.py','admin_panel.py')]
    if not app_frames:
        app_frames=[f for f in frames if os.path.basename(f.filename) in ('runtime.py','bot_emoji.py','report_delivery.py')]
    origin=(f'{os.path.basename(app_frames[-1].filename)}:{app_frames[-1].lineno}:{app_frames[-1].name}' if app_frames else 'unknown')
    action=None
    query=getattr(update,'callback_query',None)
    data=getattr(query,'data',None)
    if isinstance(data,str) and data.startswith('act_'):
        try:
            from access_policy import parse_server_action
            action=parse_server_action(data)[0]
        except ValueError:pass
    summary=f'Error type={type(error).__name__} user={uid} origin={origin}'
    if reason:summary+=f' reason={reason}'
    if action:summary+=f' action={action}'
    summary+=f' at={location}'
    if reason in EXPECTED_DELIVERY_REJECTIONS:
        logger.warning('Telegram delivery rejected; %s',redact(summary))
        return
    logger.error('%s',redact(summary))
    if SUPER_ADMIN_ID:
        try:
            await context.bot.send_message(SUPER_ADMIN_ID,'🚨 خطای داخلی\n'+redact(summary)[:1800])
        except Exception:
            logger.error('Could not send sanitized error summary')
async def run_background_ssh_task(context: ContextTypes.DEFAULT_TYPE, chat_id, func, *args):
    # بررسی می‌کنیم آیا ظرفیت خالی داریم یا نه
    if GLOBAL_SEMAPHORE.locked():
        try:
            await context.bot.send_message(chat_id=chat_id, text="⚠️ **سرور شلوغ است!**\nلطفاً چند لحظه صبر کنید تا پردازش‌های فعلی تمام شوند.")
        except Exception: pass
        return

    loop = asyncio.get_running_loop()
    
    # ورود به صف پردازش با استفاده از سمافور
    async with GLOBAL_SEMAPHORE:
        try:
            # نکته مهم: اینجا به جای None، متغیر EXECUTOR رو پاس میدیم
            ok, output = await loop.run_in_executor(EXECUTOR, func, *args)
            
            clean_out = html.escape(str(output))
            if len(clean_out) > 3500:
                clean_out = clean_out[:3500] + "\n... (Output Truncated)"

            status_icon = "✅ عملیات با موفقیت انجام شد." if ok else "❌ عملیات با خطا مواجه شد."
            msg_text = (
                f"{status_icon}\n"
                f"➖➖➖➖➖➖➖➖➖➖\n"
                f"<pre>{clean_out}</pre>"
            )
            await context.bot.send_message(chat_id=chat_id, text=msg_text, parse_mode='HTML')

        except Exception as e:
            await context.bot.send_message(chat_id=chat_id, text=f"⚠️ خطای غیرمنتظره در عملیات پس‌زمینه:\n{e}")
# ==============================================================================
