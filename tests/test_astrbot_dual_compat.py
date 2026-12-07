# -*- coding: utf-8 -*-
"""Dual-version compatibility tests for AstrBot 4.16–4.29 and AstrBot 4.30+."""

from __future__ import annotations

import ast
import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    from data.plugins.astrbot_plugin_live_stream_companion import astrbot_compat
    from data.plugins.astrbot_plugin_live_stream_companion.bilibili_live import (
        LiveDanmakuEvent,
    )
    from data.plugins.astrbot_plugin_live_stream_companion.main import (
        SyntheticBiliLiveWakeEvent,
        VTubeStudioPlugin,
    )
except ImportError:
    import astrbot_compat  # type: ignore[no-redef]
    from bilibili_live import LiveDanmakuEvent  # type: ignore[no-redef]
    from main import SyntheticBiliLiveWakeEvent, VTubeStudioPlugin  # type: ignore[no-redef]


PLUGIN_ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_DIRECT_MODULES = (
    "astrbot.core.astr_main_agent",
    "astrbot.core.astr_agent_tool_exec",
    "astrbot.core.tools.computer_tools",
    "astrbot.core.tools.message_tools",
    "astrbot.core.utils.history_saver",
    "astrbot.core.cron.events",
)
FORBIDDEN_DIRECT_SYMBOLS = ("build_begin_dialogs_boundary",)


class AstrBotDualCompatUnitTests(unittest.TestCase):
    def test_no_direct_removed_astrbot_430_imports_outside_compat_layer(self):
        violations: list[str] = []
        for py_file in sorted(PLUGIN_ROOT.rglob("*.py")):
            rel = py_file.relative_to(PLUGIN_ROOT)
            if rel.parts[0] in {"tests", ".git", "__pycache__"}:
                continue
            if rel.as_posix() == "astrbot_compat.py":
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if any(
                            alias.name == mod or alias.name.startswith(f"{mod}.")
                            for mod in FORBIDDEN_DIRECT_MODULES
                        ):
                            violations.append(
                                f"{rel.as_posix()}:{node.lineno}: import {alias.name}"
                            )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if any(
                        mod == forbidden or mod.startswith(f"{forbidden}.")
                        for forbidden in FORBIDDEN_DIRECT_MODULES
                    ):
                        violations.append(
                            f"{rel.as_posix()}:{node.lineno}: from {mod} import ..."
                        )
                    for alias in node.names:
                        if alias.name in FORBIDDEN_DIRECT_SYMBOLS:
                            violations.append(
                                f"{rel.as_posix()}:{node.lineno}: import {alias.name}"
                            )
        self.assertEqual(violations, [])

    def test_resolve_main_agent_api_prefers_430_even_with_stale_broken_legacy_module(
        self,
    ):
        class Fake430Config:
            pass

        async def fake_430_builder(**kwargs):
            return kwargs

        fake_430_mod = SimpleNamespace(
            MainAgentBuildConfig=Fake430Config,
            build_main_agent=fake_430_builder,
        )
        imported: list[str] = []

        def fake_import(name: str):
            imported.append(name)
            if name == "astrbot.core.astr_agent_runtime.main_agent":
                return fake_430_mod
            if name == "astrbot.core.astr_main_agent":
                raise ImportError(
                    "cannot import name 'build_begin_dialogs_boundary' from 'astrbot.core.agent.message'"
                )
            raise ModuleNotFoundError(name)

        with patch.object(astrbot_compat.importlib, "import_module", side_effect=fake_import):
            cfg_cls, builder_fn, backend = astrbot_compat.resolve_main_agent_api()

        self.assertIs(cfg_cls, Fake430Config)
        self.assertIs(builder_fn, fake_430_builder)
        self.assertEqual(backend, "4.30+")
        # Never touches stale astr_main_agent.py when 4.30+ runtime exists.
        self.assertEqual(imported, ["astrbot.core.astr_agent_runtime.main_agent"])

    def test_resolve_main_agent_api_falls_back_to_legacy_429(self):
        class Fake429Config:
            pass

        async def fake_429_builder(**kwargs):
            return kwargs

        fake_429_mod = SimpleNamespace(
            MainAgentBuildConfig=Fake429Config,
            build_main_agent=fake_429_builder,
        )

        def fake_import(name: str):
            if name == "astrbot.core.astr_agent_runtime.main_agent":
                raise ModuleNotFoundError(name)
            if name == "astrbot.core.astr_main_agent":
                return fake_429_mod
            raise ModuleNotFoundError(name)

        with patch.object(astrbot_compat.importlib, "import_module", side_effect=fake_import):
            cfg_cls, builder_fn, backend = astrbot_compat.resolve_main_agent_api()

        self.assertIs(cfg_cls, Fake429Config)
        self.assertIs(builder_fn, fake_429_builder)
        self.assertEqual(backend, "legacy")

    def test_resolve_main_agent_api_returns_none_when_neither_available(self):
        def fake_import(name: str):
            raise ImportError(f"missing {name}")

        with patch.object(astrbot_compat.importlib, "import_module", side_effect=fake_import):
            cfg_cls, builder_fn, backend = astrbot_compat.resolve_main_agent_api()

        self.assertIsNone(cfg_cls)
        self.assertIsNone(builder_fn)
        self.assertIsNone(backend)

    def test_resolve_tool_call_timeout_priority_and_edge_cases(self):
        cfg_all = {
            "agent": {"config": {"misc": {"tool_call_timeout": 45}}},
            "agent_runner": {"config": {"misc": {"tool_call_timeout": 75}}},
            "provider_settings": {"tool_call_timeout": 90},
        }
        self.assertEqual(astrbot_compat.resolve_tool_call_timeout(cfg_all), 45)

        cfg_429 = {
            "agent": {"config": {"misc": {}}},
            "agent_runner": {"config": {"misc": {"tool_call_timeout": " 75 "}}},
            "provider_settings": {"tool_call_timeout": 90},
        }
        self.assertEqual(astrbot_compat.resolve_tool_call_timeout(cfg_429), 75)

        cfg_legacy = {
            "provider_settings": {"tool_call_timeout": 90},
        }
        self.assertEqual(astrbot_compat.resolve_tool_call_timeout(cfg_legacy), 90)

        # Reject booleans, zeros, negatives, malformed strings, and non-mappings.
        bad_cfgs = [
            None,
            {},
            {"agent": "bad", "agent_runner": None, "provider_settings": {"tool_call_timeout": True}},
            {"agent": {"config": {"misc": {"tool_call_timeout": 0}}}},
            {"agent": {"config": {"misc": {"tool_call_timeout": -10}}}},
            {"agent": {"config": {"misc": {"tool_call_timeout": "not-a-number"}}}},
        ]
        for bad in bad_cfgs:
            self.assertEqual(astrbot_compat.resolve_tool_call_timeout(bad, default=120), 120)

    def test_build_main_agent_config_filters_unknown_kwargs_and_supports_var_kwargs(self):
        @dataclass
        class StrictConfig:
            tool_call_timeout: int
            llm_safety_mode: bool = True

        built = astrbot_compat.build_main_agent_config(
            {"agent": {"config": {"misc": {"tool_call_timeout": 60}}}},
            config_cls=StrictConfig,
            llm_safety_mode=False,
            streaming_response=False,
            future_unknown_field="ignored",
        )
        self.assertEqual(built.tool_call_timeout, 60)
        self.assertFalse(built.llm_safety_mode)

        class FlexibleConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        flex = astrbot_compat.build_main_agent_config(
            {"agent_runner": {"config": {"misc": {"tool_call_timeout": 88}}}},
            config_cls=FlexibleConfig,
            llm_safety_mode=False,
            streaming_response=False,
        )
        self.assertEqual(
            flex.kwargs,
            {
                "tool_call_timeout": 88,
                "llm_safety_mode": False,
                "streaming_response": False,
            },
        )

    def test_detach_stateless_conversation_writer_clears_430_sinks_and_preserves_hooks(
        self,
    ):
        writer = SimpleNamespace(closed=False, consume=object())
        hooks = SimpleNamespace(_context_observer=object(), on_llm_response=object())
        compressor = SimpleNamespace(request_event_emitter=writer.consume)
        rcm_cfg = SimpleNamespace(request_event_emitter=writer.consume)
        rcm = SimpleNamespace(config=SimpleNamespace(request_event_emitter=writer.consume), compressor=compressor)
        runner = SimpleNamespace(
            _conversation_event_sink=writer.consume,
            request_context_manager_config=rcm_cfg,
            request_context_manager=rcm,
            agent_hooks=hooks,
        )
        build_result = SimpleNamespace(
            agent_runner=runner,
            conversation_events=writer,
        )

        detached = astrbot_compat.detach_stateless_conversation_writer(build_result)

        self.assertTrue(detached)
        self.assertTrue(writer.closed)
        self.assertIsNone(build_result.conversation_events)
        self.assertIsNone(runner._conversation_event_sink)
        self.assertIsNone(rcm_cfg.request_event_emitter)
        self.assertIsNone(rcm.config.request_event_emitter)
        self.assertIsNone(compressor.request_event_emitter)
        self.assertIsNone(hooks._context_observer)
        # MainAgentHooks object itself stays active so OnLLMResponseEvent still fires.
        self.assertIs(runner.agent_hooks, hooks)

    def test_detach_stateless_conversation_writer_noop_on_429_and_none(self):
        self.assertFalse(astrbot_compat.detach_stateless_conversation_writer(None))
        legacy_result = SimpleNamespace(agent_runner=SimpleNamespace())
        self.assertFalse(astrbot_compat.detach_stateless_conversation_writer(legacy_result))

    def test_framework_reply_uses_compat_config_and_detaches_writer(self):
        from astrbot.core.provider.entities import LLMResponse

        plugin = object.__new__(VTubeStudioPlugin)
        plugin.config = {
            "bili_live_auto_reply_max_events": 5,
            "bili_live_auto_reply_force_full_tts": False,
            "bili_live_auto_reply_max_length": 80,
        }
        plugin._bili_reply_event_template = None
        plugin._build_bili_live_auxiliary_context = AsyncMock(return_value="")
        plugin._build_living_memory_live_context = AsyncMock(return_value="")
        plugin._build_bili_live_memory_recall_query = lambda selected: "弹幕提问"
        plugin._inject_soullink_prompt_instruction = MagicMock()
        plugin._decorate_bili_live_reply_chain = AsyncMock(side_effect=lambda sid, chain, **kw: chain)
        plugin._push_subtitle = AsyncMock()
        plugin._record_bili_auto_reply_sent = MagicMock()

        conv = SimpleNamespace(cid="conv-1", history="[]")
        conv_mgr = SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value="conv-1"),
            new_conversation=AsyncMock(return_value="conv-1"),
            get_conversation=AsyncMock(return_value=conv),
        )
        plugin.context = SimpleNamespace(
            conversation_manager=conv_mgr,
            get_config=lambda umo=None: {
                "agent": {"config": {"misc": {"tool_call_timeout": 55}}}
            },
            send_message=AsyncMock(),
        )

        writer = SimpleNamespace(closed=False, consume=object())
        sink_at_step_time: list[object] = []

        class FakeRunner:
            def __init__(self):
                self._conversation_event_sink = writer.consume
                self.agent_hooks = SimpleNamespace(_context_observer=object())

            async def step_until_done(self, max_steps: int):
                sink_at_step_time.append(self._conversation_event_sink)
                if False:
                    yield None

            def get_final_llm_resp(self):
                return LLMResponse(role="assistant", completion_text="谢谢大家来看直播！")

        captured_cfg = []

        async def fake_build_main_agent(*, event, plugin_context, config, req):
            captured_cfg.append(config)
            return SimpleNamespace(
                agent_runner=FakeRunner(),
                provider_request=req,
                conversation_events=writer,
            )

        @dataclass
        class FakeCfg:
            tool_call_timeout: int
            llm_safety_mode: bool = True
            streaming_response: bool = True

        event = LiveDanmakuEvent(
            event_type="danmaku",
            username="观众A",
            content="晚上好呀",
            raw={"cmd": "DANMU_MSG"},
        )

        import sys

        main_mod = sys.modules[VTubeStudioPlugin.__module__]
        with (
            patch.object(main_mod, "MainAgentBuildConfig", FakeCfg),
            patch.object(main_mod, "build_main_agent", side_effect=fake_build_main_agent),
        ):
            ok = asyncio.run(
                plugin._reply_to_bili_live_events_via_framework(
                    [event], "aiocqhttp:FriendMessage:10001"
                )
            )

        self.assertTrue(ok)
        self.assertEqual(len(captured_cfg), 1)
        self.assertEqual(captured_cfg[0].tool_call_timeout, 55)
        self.assertFalse(captured_cfg[0].llm_safety_mode)
        self.assertFalse(captured_cfg[0].streaming_response)
        self.assertTrue(writer.closed)
        self.assertEqual(sink_at_step_time, [None])
        plugin.context.send_message.assert_awaited_once()

    def test_framework_reply_gracefully_returns_false_when_main_agent_unavailable(self):
        plugin = object.__new__(VTubeStudioPlugin)
        plugin.config = {"bili_live_auto_reply_max_events": 5}
        plugin._bili_reply_event_template = None
        plugin._build_bili_live_auxiliary_context = AsyncMock(return_value="")
        plugin._build_living_memory_live_context = AsyncMock(return_value="")
        conv = SimpleNamespace(cid="conv-1", history="[]")
        plugin.context = SimpleNamespace(
            conversation_manager=SimpleNamespace(
                get_curr_conversation_id=AsyncMock(return_value="conv-1"),
                get_conversation=AsyncMock(return_value=conv),
            ),
        )
        event = LiveDanmakuEvent(
            event_type="danmaku",
            username="观众A",
            content="你好",
            raw={"cmd": "DANMU_MSG"},
        )

        import sys

        main_mod = sys.modules[VTubeStudioPlugin.__module__]
        with patch.object(main_mod, "build_main_agent", None):
            ok = asyncio.run(
                plugin._reply_to_bili_live_events_via_framework(
                    [event], "aiocqhttp:FriendMessage:10001"
                )
            )
        self.assertFalse(ok)


class AstrBotRealRuntimeContractTests(unittest.TestCase):
    """Contract tests running against whichever real AstrBot (4.29 or 4.30+) is active."""

    def test_real_runtime_backend_plugin_init_and_metadata_load(self):
        self.assertIn(astrbot_compat.MAIN_AGENT_BACKEND, ("4.30+", "legacy"))
        self.assertIsNotNone(astrbot_compat.MainAgentBuildConfig)
        self.assertTrue(callable(astrbot_compat.build_main_agent))

        registered_routes: list[tuple] = []

        class MinimalContext:
            def register_web_api(self, route, handler, methods, desc):
                registered_routes.append((route, methods, desc))

        plugin = VTubeStudioPlugin(MinimalContext(), {})
        self.assertIsNotNone(plugin.page_api)
        self.assertGreaterEqual(len(registered_routes), 10)

        from astrbot.core.star.star_manager import PluginManager

        meta = PluginManager._load_plugin_metadata(str(PLUGIN_ROOT))
        self.assertIsNotNone(meta)
        self.assertEqual(meta.name, "astrbot_plugin_live_stream_companion")
        self.assertEqual(meta.display_name, "我会直播圈米养你")

    def test_real_runtime_build_main_agent_and_stateless_history_preservation(self):
        from astrbot.api.provider import ProviderRequest
        from astrbot.api.star import Context
        from astrbot.core.agent.tool import ToolSet
        from astrbot.core.platform.message_session import MessageSession
        from astrbot.core.provider.entities import LLMResponse
        from astrbot.core.star.star_handler import (
            EventType,
            StarHandlerMetadata,
            star_handlers_registry,
        )

        class FakeProvider:
            def __init__(self):
                self.provider_config = {
                    "id": "fake-live-provider",
                    "max_context_tokens": 32000,
                    "modalities": ["text"],
                }

            def get_model(self) -> str:
                return "fake-model"

            def meta(self):
                return SimpleNamespace(type="openai_chat_completion")

            async def text_chat(self, *args, **kwargs):
                return LLMResponse(role="assistant", completion_text="欢迎来到直播间")

        class FakePersonaManager:
            async def resolve_selected_persona(self, *args, **kwargs):
                if astrbot_compat.MAIN_AGENT_BACKEND == "4.30+":
                    return ("default", {"prompt": "你是可爱的虚拟主播"}, False)
                return ("default", {"prompt": "你是可爱的虚拟主播"}, None, False)

            async def get_default_persona_v3(self, umo=None):
                return {"prompt": "你是可爱的虚拟主播"}

        class FakeToolManager:
            func_list: list = []

            def get_full_tool_set(self):
                return ToolSet()

            def get_registered_tools(self):
                return []

            def get_builtin_tool(self, tool_cls):
                return tool_cls() if callable(tool_cls) else None

        class FakeKBManager:
            async def retrieve(self, *args, **kwargs):
                return None

        async def _run():
            umo = "aiocqhttp:FriendMessage:424242"
            session = MessageSession.from_str(umo)
            provider = FakeProvider()

            if astrbot_compat.MAIN_AGENT_BACKEND == "4.30+":
                from astrbot.core.conversation_mgr import ConversationManager
                from astrbot.core.db.sqlite import SQLiteDatabase

                with tempfile.TemporaryDirectory() as tmpdir:
                    db = SQLiteDatabase(str(Path(tmpdir) / "test_conv.db"))
                    await db.initialize()
                    try:
                        conv_mgr = ConversationManager(db)
                        initial_history = [
                            {"role": "user", "content": "private-history-keep"},
                            {"role": "assistant", "content": "private-reply-keep"},
                        ]
                        cid = await conv_mgr.new_conversation(
                            umo, content=initial_history, title="PrivateChat"
                        )
                        conv = await conv_mgr.get_conversation(umo, cid)
                        self.assertIsNotNone(conv)

                        class Fake430Context(Context):
                            def __init__(self):
                                self.conversation_manager = conv_mgr
                                self.persona_manager = FakePersonaManager()
                                self.kb_manager = FakeKBManager()

                            def get_config(self, umo=None):
                                return {
                                    "agent": {
                                        "config": {
                                            "misc": {"tool_call_timeout": 77},
                                            "subagents": {"enabled": False},
                                        }
                                    },
                                    "provider_settings": {},
                                }

                            async def get_using_provider_async(self, umo=None, **kwargs):
                                return provider

                            def get_using_provider(self, umo=None):
                                return provider

                            def get_provider_by_id(self, provider_id):
                                return None

                            def get_llm_tool_manager(self):
                                return FakeToolManager()

                            def get_all_stars(self):
                                return []

                        ctx = Fake430Context()
                        synthetic_event = SyntheticBiliLiveWakeEvent(
                            template_event=None,
                            context=ctx,
                            session=session,
                            message="直播间弹幕测试",
                        )
                        cfg = ctx.get_config(umo=umo)
                        build_cfg = astrbot_compat.build_main_agent_config(
                            cfg,
                            llm_safety_mode=False,
                            streaming_response=False,
                        )
                        self.assertEqual(build_cfg.tool_call_timeout, 77)
                        req = ProviderRequest(
                            prompt="观众A: 主播晚上好",
                            system_prompt="你是直播间主播",
                            conversation=conv,
                            session_id=umo,
                        )
                        result = await astrbot_compat.build_main_agent(
                            event=synthetic_event,
                            plugin_context=ctx,
                            config=build_cfg,
                            req=req,
                        )
                        self.assertIsNotNone(result)
                        # In 4.30+, build_main_agent attaches ConversationEventWriter;
                        # detaching it must succeed and preserve existing DB history.
                        self.assertTrue(
                            astrbot_compat.detach_stateless_conversation_writer(result)
                        )
                        runner = result.agent_runner
                        async for _ in runner.step_until_done(4):
                            pass
                        llm_resp = runner.get_final_llm_resp()
                        self.assertIsNotNone(llm_resp)
                        self.assertEqual(llm_resp.role, "assistant")
                        self.assertEqual(llm_resp.completion_text, "欢迎来到直播间")

                        # Verify bound session's real history in SQLite was NOT wiped!
                        reloaded = await conv_mgr.get_conversation(umo, cid)
                        self.assertIsNotNone(reloaded)
                        reloaded_msgs = json.loads(reloaded.history)
                        self.assertEqual(
                            [(m["role"], m["content"]) for m in reloaded_msgs],
                            [
                                ("user", "private-history-keep"),
                                ("assistant", "private-reply-keep"),
                            ],
                        )
                    finally:
                        await db.engine.dispose()
            else:
                from astrbot.core.conversation_mgr import Conversation

                conv = Conversation(
                    platform_id="aiocqhttp",
                    user_id=umo,
                    cid="legacy-conv-1",
                    history="[]",
                )

                class Fake429Context(Context):
                    def __init__(self):
                        self.persona_manager = FakePersonaManager()
                        self.kb_manager = FakeKBManager()
                        self.subagent_orchestrator = None

                    def get_config(self, umo=None):
                        return {
                            "agent_runner": {
                                "config": {"misc": {"tool_call_timeout": 66}}
                            },
                            "provider_settings": {},
                        }

                    async def get_using_provider_async(self, umo=None, **kwargs):
                        return provider

                    def get_using_provider(self, umo=None):
                        return provider

                    def get_provider_by_id(self, provider_id):
                        return None

                    def get_llm_tool_manager(self):
                        return FakeToolManager()

                    def get_all_stars(self):
                        return []

                ctx = Fake429Context()
                synthetic_event = SyntheticBiliLiveWakeEvent(
                    template_event=None,
                    context=ctx,
                    session=session,
                    message="直播间弹幕测试",
                )
                cfg = ctx.get_config(umo=umo)
                build_cfg = astrbot_compat.build_main_agent_config(
                    cfg,
                    llm_safety_mode=False,
                    streaming_response=False,
                )
                self.assertEqual(build_cfg.tool_call_timeout, 66)
                req = ProviderRequest(
                    prompt="观众A: 主播晚上好",
                    system_prompt="你是直播间主播",
                    conversation=conv,
                    session_id=umo,
                )
                result = await astrbot_compat.build_main_agent(
                    event=synthetic_event,
                    plugin_context=ctx,
                    config=build_cfg,
                    req=req,
                )
                self.assertIsNotNone(result)
                self.assertFalse(
                    astrbot_compat.detach_stateless_conversation_writer(result)
                )
                runner = result.agent_runner
                async for _ in runner.step_until_done(4):
                    pass
                llm_resp = runner.get_final_llm_resp()
                self.assertIsNotNone(llm_resp)
                self.assertEqual(llm_resp.role, "assistant")
                self.assertEqual(llm_resp.completion_text, "欢迎来到直播间")

        observed_llm_responses: list[str] = []

        async def _fake_on_llm_response(ev, resp):
            observed_llm_responses.append(getattr(resp, "completion_text", ""))

        fake_resp_handler = StarHandlerMetadata(
            event_type=EventType.OnLLMResponseEvent,
            handler_full_name="test.fake_on_llm_response",
            handler_name="fake_on_llm_response",
            handler_module_path="test.compat_hook",
            handler=_fake_on_llm_response,
            event_filters=[],
        )

        def _fake_get_handlers(event_type, *args, **kwargs):
            if event_type == EventType.OnLLMResponseEvent:
                return [fake_resp_handler]
            return []

        with patch.object(
            star_handlers_registry,
            "get_handlers_by_event_type",
            side_effect=_fake_get_handlers,
        ):
            asyncio.run(_run())

        self.assertEqual(observed_llm_responses, ["欢迎来到直播间"])


if __name__ == "__main__":
    unittest.main()
