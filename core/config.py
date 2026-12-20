"""项目级内置常量：URL、路径、与 .env 同步的默认值。

与 ``core.settings`` 的分工:本模块只放**仓库内置**常量/路径锚点;可运行时覆盖的项在
SQLite ``settings`` 表,由 GUI 读写,空值再回退到此处。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def _is_frozen() -> bool:
    """PyInstaller 冻结(EXE)运行时为 True;源码模式恒为 False。"""
    return bool(getattr(sys, "frozen", False))


def _source_root() -> Path:
    # 本文件位于 core/,项目根为其上一级
    return Path(__file__).resolve().parent.parent


# ----- 路径根(只读资源 vs 可写数据)-----
# onefile 下 __file__ 位于临时解包目录(_MEIxxxx / sys._MEIPASS),退出即删。因此必须拆成两类:
#   RESOURCE_DIR  只读资源根:源码模式=项目根;冻结后=PyInstaller 解包目录(sys._MEIPASS)。
#                 assets/ 等随包分发的静态资源从这里读。
#   DATA_DIR      可写数据根:源码模式=项目根;冻结后默认=exe 所在目录,可用环境变量
#                 PDDBOT_DATA_DIR 覆盖(便于 QA 用隔离目录跑)。db/logs/captures/.env/
#                 storage_state.json 等可变数据一律落在这里,绝不写进临时解包目录。
#   ROOT          兼容别名,= DATA_DIR。settings 里相对路径的基准、GUI 显示的「项目根」都指它。
if _is_frozen():
    RESOURCE_DIR = Path(
        getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)
    ).resolve()
else:
    RESOURCE_DIR = _source_root()


def _resolve_data_dir() -> Path:
    override = (os.getenv("PDDBOT_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if _is_frozen():
        return Path(sys.executable).resolve().parent
    return _source_root()


DATA_DIR = _resolve_data_dir()
ROOT = DATA_DIR  # 兼容旧代码:可写数据根(源码模式=项目根,行为不变)

# .env 只从数据目录加载(源码模式即项目根);文件不存在时 load_dotenv 静默跳过。
# 打包时不会把 .env 放进包内,也不会从 _MEIPASS 读取。
load_dotenv(ROOT / ".env")

# ----- URL -----
CHAT_URL = "https://mms.pinduoduo.com/chat-merchant/index.html"
LOGIN_URL = "https://mms.pinduoduo.com/login"
ORDER_LIST_API = "https://mms.pinduoduo.com/latitude/order/userAllOrder"
CHAT_LIST_API = "https://mms.pinduoduo.com/plateau/chat/list"
REDEEM_PAGE_URL = "https://mms.pinduoduo.com/orders/order/verify"

# ----- 路径 -----
STORAGE_STATE_PATH = ROOT / "storage_state.json"
CAPTURES_DIR = ROOT / "captures"
LOGS_DIR = ROOT / "logs"
ASSETS_DIR = RESOURCE_DIR / "assets"
# GUI 应用图标(拼多多客服 bot)
ASSETS_APP_ICON = ASSETS_DIR / "@assets" / "icon.png"
DB_DIR = ROOT / "db"
DB_PATH = DB_DIR / "pddbot.db"

# S2 引导「如何获取卡券码」教程图：默认使用 @assets/cardguide.JPG，若无则回退 card_code_guide.png
_CARD_GUIDE_PRIMARY = ASSETS_DIR / "@assets" / "cardguide.JPG"
_CARD_GUIDE_LEGACY = ASSETS_DIR / "card_code_guide.png"
CARD_CODE_GUIDE_IMAGE = (
    _CARD_GUIDE_PRIMARY
    if _CARD_GUIDE_PRIMARY.is_file()
    else _CARD_GUIDE_LEGACY
)

# 只创建可写数据目录;assets 是只读资源,源码模式仍保持原有mkdir行为。
for d in (CAPTURES_DIR, LOGS_DIR, DB_DIR):
    d.mkdir(parents=True, exist_ok=True)
if not _is_frozen():
    for d in (ASSETS_DIR, ASSETS_DIR / "@assets"):
        d.mkdir(exist_ok=True)

# ----- 浏览器 -----
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/129.0.0.0 Safari/537.36"
)
VIEWPORT = {"width": 1440, "height": 900}

# ----- 总开关 -----
def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "y", "on")


BOT_ENABLED = _bool("BOT_ENABLED", True)
DRY_RUN = _bool("DRY_RUN", False)

# ----- LLM -----
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

# ----- 行为参数 -----
ESCALATE_WEBHOOK = os.getenv("ESCALATE_WEBHOOK", "").strip() or None

_wl = (os.getenv("WHITELIST_UIDS") or "").strip()
WHITELIST_UIDS = {u.strip() for u in _wl.split(",") if u.strip()}
