"""只读探测双端 target 能力（网页版 / PddWorkbench 客户端）。

只做只读探测：不启动浏览器、不连接 CDP（仅 HTTP GET /json/version、/json/list 探活）、
不杀进程、不写工作台目录、不读取/解密 WBChat 加密库。

用法：
    .venv\\Scripts\\python.exe scripts\\probe_targets.py
    .venv\\Scripts\\python.exe scripts\\probe_targets.py --json
    .venv\\Scripts\\python.exe scripts\\probe_targets.py --endpoint 127.0.0.1:9222 --timeout 1.0
    .venv\\Scripts\\python.exe scripts\\probe_targets.py --registry
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 允许直接 `python scripts/probe_targets.py` 运行
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from runtime.endpoints import registry_summary  # noqa: E402
from runtime.targets import probe_targets  # noqa: E402


def _summary(probe: dict) -> str:
    web = probe.get("web") or {}
    client = probe.get("client") or {}
    dec = probe.get("decision") or {}
    lines = [
        "== 双端 target 只读探测 ==",
        f"checked_at: {probe.get('checked_at')}",
        f"请求模式: {probe.get('requested_mode')}",
        f"[web] installed={web.get('installed')} channel={web.get('channel')} "
        f"chrome={web.get('browser_executable') or '(无)'} chat_url={web.get('chat_url')}",
        f"[client] installed={client.get('installed')} running={client.get('running')} "
        f"install_path={client.get('install_path') or '(未探测到)'}",
        f"[client] cdp_endpoint={client.get('cdp_endpoint') or '(未配置)'} "
        f"configured={client.get('cdp_endpoint_configured')} reachable={client.get('cdp_reachable')} "
        f"target_found={client.get('cdp_target_found')} target_kind={client.get('cdp_target_kind')}",
        f"[client] devtools_active_port={client.get('devtools_active_port')} "
        f"cdp_error={client.get('cdp_error') or '(无)'}",
        f"[client] capabilities={json.dumps(client.get('capabilities'), ensure_ascii=False)}",
        f"[client] import_capabilities={json.dumps(client.get('import_capabilities'), ensure_ascii=False)}",
        f"[decision] ok={dec.get('ok', True)} resolved={dec.get('resolved_mode')} "
        f"fallback_used={dec.get('fallback_used')} reason={dec.get('reason')}",
        f"fallback_hint: {probe.get('fallback_hint')}",
    ]
    for t in (dec.get("trace") or []):
        lines.append(f"  trace: {t}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="只读探测 web / PddWorkbench 客户端 target 能力")
    ap.add_argument("--endpoint", default=None, help="临时覆盖 CDP 端点（host:port 或 http://host:port）")
    ap.add_argument("--mode", default=None, help="临时覆盖请求模式（auto/web/client_cdp/client_import）")
    ap.add_argument("--timeout", type=float, default=1.0, help="CDP 探测超时秒（默认 1.0）")
    ap.add_argument("--exe", default=None, help="临时覆盖 PddWorkbench.exe 路径（只读探测）")
    ap.add_argument("--user-data-dir", default=None, help="临时覆盖客户端用户数据目录（只读探测）")
    ap.add_argument("--no-process-check", action="store_true", help="不探测进程（仅路径/端口）")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    ap.add_argument("--registry", action="store_true", help="只输出端点注册表摘要")
    args = ap.parse_args(argv)

    if args.registry:
        print(json.dumps(registry_summary(), ensure_ascii=False, indent=2))
        return 0

    probe = probe_targets(
        timeout=args.timeout,
        requested_mode=args.mode,
        client_endpoint=args.endpoint,
        exe_path=args.exe,
        user_data_dir=args.user_data_dir,
        process_check=not args.no_process_check,
    )
    if args.json:
        print(json.dumps(probe, ensure_ascii=False, indent=2))
    else:
        print(_summary(probe))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
