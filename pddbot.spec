# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置: pddbot onefile + windowed。

构建(推荐,可重复执行)::

    powershell -ExecutionPolicy Bypass -File scripts\\build_exe.ps1

等价的直接命令(项目根目录)::

    .venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean pddbot.spec

产物: ``dist\\pddbot.exe``(单文件、无控制台、图标 packaging/pddbot.ico)。

打包清单与边界:
* 入口 ``pddbot_entry.py``(源码/EXE 共用;windowed 下先绑定 stdout/stderr 再导入 gui.app);
* ``assets/`` 只读资源 → 运行时位于 ``sys._MEIPASS/assets``(core.config.RESOURCE_DIR);
* PySide6(QtCore/QtGui/QtWidgets 及其 platforms / styles / imageformats 插件,由 PyInstaller
  的 PySide6 hooks 自动收集);
* Playwright 的 Python 包 + driver(node.exe + package/*.js, 由 playwright 自带 hook 收集);
  **不打包** Chromium/Chrome 浏览器本体,运行时默认用系统 Chrome(channel=chrome);
* langchain / langchain-core / langchain-openai / langgraph / langsmith / openai / httpx /
  pydantic / loguru / python-dotenv 等运行时依赖(hiddenimports + metadata 一并收集);
* 知识库/边界引擎整包 ``knowledge``(workbench / archive / importer / sanitize / corpus /
  category_packs / baseline_rules / generator / policy / arbiter / fastlane / pipeline /
  scenes / handoff / output_guard / service)与 runtime 新模块(targets / endpoints /
  workbench_bridge);全部为纯 Python + SQLite,无额外数据文件(可写的 raw_chats 属于运行期
  数据目录 DATA_DIR,不进包);
* 明确**排除**本地数据: .env、db/*.db、storage_state.json、logs/、captures/、.venv、build、
  dist、tests、qa 等,一律不进入包内。数据目录规则见 core/config.py 与 packaging/README.md。
"""
from __future__ import annotations

import importlib.metadata
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

PROJECT_ROOT = Path(SPECPATH).resolve()
APP_NAME = "pddbot"
ICON_FILE = PROJECT_ROOT / "packaging" / "pddbot.ico"

# ---------------------------------------------------------------------------
# 数据文件(只读资源,运行时在 sys._MEIPASS 下)
# ---------------------------------------------------------------------------
datas: list[tuple[str, str]] = []

# 1) 静态资源(图标、卡券引导图等)。整目录收集,保留 assets/@assets/... 结构。
datas.append((str(PROJECT_ROOT / "assets"), "assets"))

# 2) Playwright driver(node.exe + package/*.js ...)。playwright 自带的 PyInstaller hook 也会
#    收集一次;这里显式再收集以保证不依赖 hook 自动发现(PyInstaller 会去重)。
try:
    datas += collect_data_files("playwright")
except Exception as exc:  # pragma: no cover - 构建期日志
    print(f"[pddbot.spec] collect_data_files('playwright') failed: {exc!r}")

# 3) 关键依赖的 dist-info(部分库运行期用 importlib.metadata.version 读版本号)。
_METADATA_DISTS = [
    "playwright",
    "greenlet",
    "pyee",
    "loguru",
    "python-dotenv",
    "langchain",
    "langchain-core",
    "langchain-openai",
    "langgraph",
    "langgraph-checkpoint",
    "langgraph-prebuilt",
    "langgraph-sdk",
    "langsmith",
    "openai",
    "pydantic",
    "pydantic-core",
    "httpx",
    "httpcore",
    "anyio",
    "tenacity",
    "tiktoken",
    "jiter",
    "distro",
    "sniffio",
    "PySide6",
    "shiboken6",
    "PySide6-Essentials",
    "PySide6-Addons",
]
_installed = {d.metadata["Name"].lower() for d in importlib.metadata.distributions() if d.metadata["Name"]}
for _dist in _METADATA_DISTS:
    if _dist.lower() in _installed:
        try:
            datas += copy_metadata(_dist)
        except Exception as exc:  # pragma: no cover
            print(f"[pddbot.spec] copy_metadata({_dist!r}) failed: {exc!r}")

# ---------------------------------------------------------------------------
# 隐式导入(静态分析抓不到的动态 import)
# ---------------------------------------------------------------------------
hiddenimports: list[str] = []


def _collect(pkg: str, *, skip_tests: bool = True) -> list[str]:
    try:
        mods = collect_submodules(pkg)
    except Exception as exc:  # pragma: no cover
        print(f"[pddbot.spec] collect_submodules({pkg!r}) failed: {exc!r}")
        return []
    if skip_tests:
        mods = [m for m in mods if ".tests" not in m and not m.endswith(".tests")]
    return mods


# LLM 栈(langchain 1.x / langgraph 1.x 内部有不少按名字动态加载的模块)
for _pkg in (
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langgraph",
    "langgraph_sdk",
    "langsmith",
    "openai",
):
    hiddenimports += _collect(_pkg)

# 本项目的业务模块(入口只静态导入 gui.app;bot / runtime / tools / llm / knowledge 在运行期按需导入)
for _pkg in ("core", "gui", "gui.pages", "llm", "runtime", "tools", "knowledge"):
    hiddenimports += _collect(_pkg)
hiddenimports.append("bot")

# Playwright 异步 API 与驱动
hiddenimports += _collect("playwright")

# 其它运行期常用但可能被延迟导入的包
hiddenimports += [
    "loguru",
    "dotenv",
    "playwright.async_api",
    "playwright._impl._driver",
    "sqlite3",
    "ssl",
    "certifi",
    "httpx",
    "httpcore",
    "anyio",
    "anyio._backends._asyncio",
    "pydantic",
    "packaging",
    "packaging.version",
]

# Qt 图标/图片插件依赖(即使当前源码未直接 import 也确保 SVG/JPEG 插件链完整)
hiddenimports += [
    "PySide6.QtSvg",
    "PySide6.QtNetwork",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
]

# ---------------------------------------------------------------------------
# 排除:无关的重型包 + 一律不进包的本地数据/开发产物
# ---------------------------------------------------------------------------
excludes = [
    # 开发/测试/本地数据(部分并非 Python 包,写上以防被 hooks 误收)
    "tests",
    "qa",
    "build",
    "dist",
    "scripts",
    "pytest",
    "IPython",
    "jupyter",
    "notebook",
    "matplotlib",
    "numpy",
    "pandas",
    "scipy",
    "PIL",
    "tkinter",
    "_tkinter",
    "PyQt5",
    "PyQt6",
    "PySide2",
    # PySide6 中未使用的大块模块(QtWebEngine/Quick/3D/Multimedia 等)
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtDesigner",
    "PySide6.QtUiTools",
    "PySide6.QtTest",
    "PySide6.QtSql",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSerialBus",
    "PySide6.QtWebSockets",
    "PySide6.QtWebChannel",
    "PySide6.QtWebView",
    "PySide6.QtTextToSpeech",
    "PySide6.QtHelp",
    "PySide6.QtPrintSupport",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtXml",
    "PySide6.QtConcurrent",
    "PySide6.QtDBus",
    "PySide6.QtStateMachine",
    "PySide6.QtScxml",
    "PySide6.QtRemoteObjects",
    "PySide6.QtSpatialAudio",
    "PySide6.QtHttpServer",
    "PySide6.QtNetworkAuth",
    "PySide6.QtAxContainer",
    "PySide6.QtSvgWidgets",
]

# ---------------------------------------------------------------------------
# Analysis / PYZ / EXE
# ---------------------------------------------------------------------------
a = Analysis(
    [str(PROJECT_ROOT / "pddbot_entry.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # --windowed: 无控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON_FILE) if ICON_FILE.is_file() else None,
)
