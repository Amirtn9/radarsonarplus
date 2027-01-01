"""Offline behavioral checks of the real handler and capacity method bodies."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, Mock

ROOT=Path(__file__).resolve().parents[1]


def load_functions(path,names,scope,cls=None):
    module=ast.parse((ROOT/path).read_text())
    body=next(n.body for n in module.body if isinstance(n,ast.ClassDef) and n.name==cls) if cls else module.body
    functions=[n for n in body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    assert len(functions)==len(names)
    for node in functions:
        node.returns=None
        for arg in (*node.args.args,*node.args.kwonlyargs):arg.annotation=None
    exec(compile(ast.Module(body=functions,type_ignores=[]),str(path),'exec'),scope)
    return scope


class PremiumNavigationTests(TestCase):
    def test_start_at_capacity_is_navigation_and_closes_wizard(self):
        nav=AsyncMock()
        registration=AsyncMock()
        scope=load_functions('bot_logic_mod/menu.py',{'start'},dict(
            USER_ACTIVE_TASKS={},register_user_logic=registration,show_main_menu=nav,
            cronjobs=SimpleNamespace(IS_SYSTEM_INITIALIZED=True),ConversationHandler=SimpleNamespace(END=-1),
        ))
        update=SimpleNamespace(effective_user=SimpleNamespace(id=42))
        context=SimpleNamespace(user_data={'old_wizard':'old'})
        self.assertEqual(asyncio.run(scope['start'](update,context)),-1)
        self.assertEqual(context.user_data,{})
        registration.assert_awaited_once_with(update,context)
        nav.assert_awaited_once_with(update,context)

    def test_all_add_paths_show_actual_shared_quota_and_return_home(self):
        async def run(func,*args):return func(*args)
        db=SimpleNamespace(workspace_owner=lambda uid:41,get_all_user_servers=lambda uid:[1,2],
                           workspace_server_limit=lambda uid:2)
        edit=AsyncMock()
        scope=load_functions('bot_logic_mod/servers.py',
            {'_server_quota_message','_guard_server_add','add_server_start','add_server_start_menu',
             'add_server_step_start','add_server_linear_start'},dict(
            db=db,run_sync=run,SUPER_ADMIN_ID=1,safe_edit_message=edit,
            keyboard=SimpleNamespace(back_btn=lambda *a:a),ConversationHandler=SimpleNamespace(END=-1)))
        update=SimpleNamespace(effective_user=SimpleNamespace(id=42))
        for name in ('add_server_start','add_server_start_menu','add_server_step_start','add_server_linear_start'):
            self.assertEqual(asyncio.run(scope[name](update,object())),-1)
            self.assertIn('2 از 2',edit.call_args.args[1])
            self.assertIn('فضای کاری مشترک',edit.call_args.args[1])
            self.assertEqual(edit.call_args.kwargs['reply_markup'][0],'v6_home')
        db.workspace_server_limit=lambda uid:10
        self.assertIsNone(asyncio.run(scope['_server_quota_message'](42)))

    def test_commands_are_excluded_from_wizard_text_inputs(self):
        tree=ast.parse((ROOT/'dispatcher.py').read_text())
        for call in ast.walk(tree):
            if isinstance(call,ast.Call) and isinstance(call.func,ast.Name) and call.func.id=='MessageHandler' and call.args:
                self.assertNotEqual(ast.unparse(call.args[0]),'filters.TEXT')
                self.assertNotEqual(ast.unparse(call.args[0]),'filters.TEXT | filters.Document.ALL')
        self.assertIn('start = _modules[1].start',(ROOT/'bot_logic.py').read_text())

    def test_commercial_capacity_lookup_resolves_owner(self):
        import sys
        from unittest.mock import patch
        subscription=Mock(return_value={'limits':{'servers':10}})
        db=SimpleNamespace(workspace_owner=Mock(return_value=41),workspace_members=Mock(),execute=Mock())
        scope=load_functions('database.py',{'workspace_server_limit'},{},cls='Database')
        with patch.dict(sys.modules,{'billing':SimpleNamespace(Billing=lambda db:SimpleNamespace(workspace_subscription=subscription))}):
            self.assertEqual(scope['workspace_server_limit'](db,42),10)
        subscription.assert_called_once_with(41)
        db.workspace_members.assert_not_called()
