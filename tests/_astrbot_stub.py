import importlib
import importlib.util
import sys
import tempfile
import types
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

from PIL import Image as PILImage

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "astrbot_plugin_jimi_hearthstone"


class StubLogger:
    def __init__(self):
        self.records: List[Tuple[str, str]] = []

    def info(self, msg, *args):
        self.records.append(("info", msg % args if args else str(msg)))

    def warning(self, msg, *args):
        self.records.append(("warning", msg % args if args else str(msg)))

    def error(self, msg, *args):
        self.records.append(("error", msg % args if args else str(msg)))

    def debug(self, msg, *args):
        self.records.append(("debug", msg % args if args else str(msg)))


class Plain:
    def __init__(self, text: str = ""):
        self.text = text


class Image:
    def __init__(self, data: bytes = b""):
        self.data = data

    @classmethod
    def fromBytes(cls, data: bytes):
        return cls(data)


class Node:
    def __init__(self, uin="", name="", content=None):
        self.uin = uin
        self.name = name
        self.content = list(content or [])


class Nodes:
    def __init__(self, nodes=None):
        self.nodes = list(nodes or [])


class At:
    def __init__(self, qq: str = "", name: str = ""):
        self.qq = str(qq)
        self.name = name


class MessageChain:
    def __init__(self, chain=None):
        self.chain = list(chain or [])


class FakeMessageObj:
    def __init__(self, message=None):
        self.message = list(message or [])


class FakeEvent:
    def __init__(
        self,
        text: str = "",
        *,
        group_id: str = "10086",
        sender_id: str = "20001",
        sender_name: str = "测试群友",
        self_id: str = "99999",
        platform_id: str = "qq_main",
        platform_name: str = "aiocqhttp",
        role: str = "member",
        components: Optional[List[Any]] = None,
    ):
        self._text = text
        self._group_id = group_id
        self._sender_id = sender_id
        self._sender_name = sender_name
        self._self_id = self_id
        self._platform_id = platform_id
        self._platform_name = platform_name
        self.role = role
        self.stopped = False
        if group_id:
            self.unified_msg_origin = f"{platform_id}:GroupMessage:{group_id}"
        else:
            self.unified_msg_origin = f"{platform_id}:FriendMessage:{sender_id}"
        self.message_obj = FakeMessageObj(components or [Plain(text)])

    def get_message_str(self) -> str:
        return self._text

    def get_platform_id(self) -> str:
        return self._platform_id

    def get_platform_name(self) -> str:
        return self._platform_name

    def get_group_id(self) -> str:
        return self._group_id

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_sender_name(self) -> str:
        return self._sender_name

    def get_self_id(self) -> str:
        return self._self_id

    def is_admin(self) -> bool:
        return self.role == "admin"

    def stop_event(self):
        self.stopped = True

    def plain_result(self, text: str):
        return ("plain", text)

    def chain_result(self, content: list):
        return ("chain", list(content))


@dataclass
class FakeLLMResponse:
    completion_text: str = ""
    text: str = ""
    content: str = ""
    result_chain: Any = None


@dataclass
class FakePlatformMeta:
    id: str
    name: str


class FakePlatform:
    def __init__(self, pid: str, pname: str = "aiocqhttp"):
        self._meta = FakePlatformMeta(pid, pname)

    def meta(self):
        return self._meta


class FakePlatformManager:
    def __init__(self, platforms=None):
        self._platforms = list(platforms or [])

    def get_insts(self):
        return list(self._platforms)


class FakeContext:
    def __init__(
        self,
        *,
        provider_id: Optional[str] = "mock-provider",
        llm_handler: Optional[Callable[..., Any]] = None,
        platforms=None,
        admins=(),
    ):
        self.provider_id = provider_id
        self.llm_handler = llm_handler
        self.llm_calls: List[dict] = []
        self.text_chat_calls: int = 0
        self.sent_messages: List[Tuple[str, MessageChain]] = []
        self.platform_manager = FakePlatformManager(platforms)
        self.astrbot_config = {"admins_id": list(admins)}

    async def get_current_chat_provider_id(self, umo: str = ""):
        return self.provider_id

    async def llm_generate(self, *, chat_provider_id: str, prompt: str, system_prompt: str = ""):
        self.llm_calls.append(
            {
                "chat_provider_id": chat_provider_id,
                "prompt": prompt,
                "system_prompt": system_prompt,
            }
        )
        if self.llm_handler is not None:
            return await self.llm_handler(
                chat_provider_id=chat_provider_id,
                prompt=prompt,
                system_prompt=system_prompt,
            )
        return FakeLLMResponse(completion_text="")

    def get_using_provider(self, umo: str = ""):
        ctx = self

        class _LegacyProvider:
            async def text_chat(self, *args, **kwargs):
                ctx.text_chat_calls += 1
                return FakeLLMResponse(completion_text="legacy")

        return _LegacyProvider()

    async def send_message(self, umo: str, message_chain: MessageChain):
        self.sent_messages.append((umo, message_chain))


_STUB_DATA_DIR = Path(tempfile.mkdtemp(prefix="hs_plugin_test_data_"))


def set_stub_data_dir(path: Path):
    global _STUB_DATA_DIR
    _STUB_DATA_DIR = Path(path)


def install_stubs() -> StubLogger:
    """Install minimal AstrBot v4 module stubs into sys.modules and register plugin package."""
    if "astrbot.api" in sys.modules:
        logger_inst = sys.modules["astrbot.api"].logger
    else:
        logger_inst = StubLogger()

        astrbot_mod = types.ModuleType("astrbot")
        api_mod = types.ModuleType("astrbot.api")
        event_mod = types.ModuleType("astrbot.api.event")
        comp_mod = types.ModuleType("astrbot.api.message_components")
        star_mod = types.ModuleType("astrbot.api.star")

        class _EventMessageType:
            ALL = "ALL"
            GROUP_MESSAGE = "GROUP_MESSAGE"
            PRIVATE_MESSAGE = "PRIVATE_MESSAGE"

        class _Filter:
            EventMessageType = _EventMessageType

            @staticmethod
            def command(name="", *args, alias=None, **kwargs):
                def _decorator(fn):
                    fn._cmd_name = name
                    fn._cmd_aliases = tuple(sorted(alias)) if alias else ()
                    return fn

                return _decorator

            @staticmethod
            def event_message_type(*args, **kwargs):
                return lambda fn: fn

            @staticmethod
            def on_astrbot_loaded():
                return lambda fn: fn

        class _Star:
            def __init__(self, context=None, config=None):
                self.context = context
                self.config = config

        class _StarTools:
            @staticmethod
            def get_data_dir(plugin_name: Optional[str] = None) -> Path:
                d = _STUB_DATA_DIR / (plugin_name or PACKAGE_NAME)
                d.mkdir(parents=True, exist_ok=True)
                return d

        def _register(*args, **kwargs):
            return lambda cls: cls

        api_mod.AstrBotConfig = dict
        api_mod.logger = logger_inst

        event_mod.AstrMessageEvent = FakeEvent
        event_mod.MessageChain = MessageChain
        event_mod.filter = _Filter

        comp_mod.At = At
        comp_mod.Image = Image
        comp_mod.Node = Node
        comp_mod.Nodes = Nodes
        comp_mod.Plain = Plain

        star_mod.Context = FakeContext
        star_mod.Star = _Star
        star_mod.StarTools = _StarTools
        star_mod.register = _register

        astrbot_mod.api = api_mod
        sys.modules["astrbot"] = astrbot_mod
        sys.modules["astrbot.api"] = api_mod
        sys.modules["astrbot.api.event"] = event_mod
        sys.modules["astrbot.api.message_components"] = comp_mod
        sys.modules["astrbot.api.star"] = star_mod

    if PACKAGE_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE_NAME,
            str(PLUGIN_ROOT / "__init__.py"),
            submodule_search_locations=[str(PLUGIN_ROOT)],
        )
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE_NAME] = pkg
        if spec.loader is not None:
            spec.loader.exec_module(pkg)

    return logger_inst


def make_test_png(color=(120, 80, 50), size=(256, 256)) -> bytes:
    img = PILImage.new("RGBA", size, color + (255,) if len(color) == 3 else color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_test_jpeg(color=(150, 90, 60), size=(512, 512)) -> bytes:
    img = PILImage.new("RGB", size, color)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def collect_gen(agen) -> list:
    out = []
    async for item in agen:
        out.append(item)
    return out
