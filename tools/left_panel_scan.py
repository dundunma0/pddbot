"""左侧会话列表扫描:只认小红点,供主循环「待办任务 → 点红点会话」使用。

只用红点判断是否需要处理:红点在 = 有未读消息待回复,红点不在 = 已经回复过了。

``collect_rows_needing_action`` 批量找待处理行(只保留有红点的);
``get_row_by_uid`` 供点开某个会话后按 uid 重新取一次最新摘要文本用
(不过滤红点,因为点开会话可能已经让红点消失了)。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from playwright.async_api import Page

_COLLECT_JS = """
(onlyRedDot) => {
  if (onlyRedDot === undefined) onlyRedDot = true;
  const selectors = [
    'div.chat-list-box li.chat-item',
    'ul.timeout-unreply li.chat-item',
    '.left-panel li.chat-item',
    'div.left-panel li.chat-item',
    'aside li.chat-item',
  ];
  const seen = new Set();
  const rows = [];
  for (const sel of selectors) {
    try {
      for (const li of document.querySelectorAll(sel)) {
        if (seen.has(li)) continue;
        seen.add(li);
        rows.push(li);
      }
    } catch (e) {}
  }

  const out = [];
  for (const li of rows) {
    const box = li.querySelector('.chat-item-box') || li;
    const text = String(li.innerText || '').replace(/\\s+/g, ' ').trim();

    let redDot = false;
    const portrait = li.querySelector('.chat-portrait');
    if (portrait) {
      for (const iel of portrait.querySelectorAll('i')) {
        const st = window.getComputedStyle(iel);
        if (st.display === 'none' || st.visibility === 'hidden') continue;
        const r = iel.getBoundingClientRect();
        if (r.width < 3 || r.height < 3 || r.width > 20 || r.height > 20) continue;
        const bg = st.backgroundColor || '';
        // 只要偏红的小圆点(未读),勿把橙色「已等待」等其它色标当成红点
        const m = bg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/i);
        if (!m) continue;
        const rr = +m[1], gg = +m[2], bb = +m[3];
        if (rr >= 180 && gg <= 130 && bb <= 130 && rr > gg + 40 && rr > bb + 40) {
          redDot = true;
          break;
        }
      }
    }

    if (onlyRedDot && !redDot) continue;

    let uid = '';
    const attrNames = [
      'data-uid', 'data-user-id', 'data-userid', 'data-buyer-id',
      'data-conv-uid', 'data-convid', 'data-id',
    ];
    const nodes = [li, box];
    for (const el of nodes) {
      if (!el || !el.getAttribute) continue;
      for (const a of attrNames) {
        const v = el.getAttribute(a);
        if (v && /^\\d{6,}$/.test(String(v).trim())) {
          uid = String(v).trim();
          break;
        }
      }
      if (uid) break;
    }
    if (!uid) {
      const html = (li.outerHTML || '').slice(0, 1200);
      const m = html.match(/\\b(\\d{10,20})\\b/);
      if (m) uid = m[1];
    }

    out.push({
      uid,
      preview: text.slice(0, 200),
      red_dot: redDot,
    });
  }
  return out;
}
"""


async def _scan(page: "Page", only_red_dot: bool = True) -> list[dict[str, Any]]:
    """底层扫描,可选是否只保留带红点的行(见 ``collect_rows_needing_action``/``get_row_by_uid``)。"""
    for fr in [page.main_frame, *page.frames]:
        if fr.is_detached():
            continue
        try:
            raw = await fr.evaluate(_COLLECT_JS, only_red_dot)
        except Exception as e:
            logger.debug("[left_panel_scan] frame evaluate: {}", e)
            continue
        if not isinstance(raw, list) or not raw:
            continue
        by_uid: dict[str, dict[str, Any]] = {}
        no_uid: list[dict[str, Any]] = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            uid = str(row.get("uid") or "").strip()
            rec = {
                "uid": uid,
                "preview": str(row.get("preview") or ""),
                "red_dot": bool(row.get("red_dot")),
            }
            if uid:
                if uid in by_uid:
                    p = by_uid[uid]
                    p["red_dot"] = p["red_dot"] or rec["red_dot"]
                    if len(rec["preview"]) > len(p["preview"]):
                        p["preview"] = rec["preview"]
                else:
                    by_uid[uid] = rec
            else:
                no_uid.append(rec)
        out = list(by_uid.values()) + no_uid
        if out:
            return out
    return []


async def collect_rows_needing_action(page: "Page") -> list[dict[str, Any]]:
    """返回带红点、需跟进的会话行摘要. uid 可能为空(需依赖后续点选)."""
    out = await _scan(page, only_red_dot=True)
    if out:
        logger.info("[left_panel_scan] 命中 {} 条待跟进会话行(有 uid 已去重)", len(out))
        return out
    logger.debug("[left_panel_scan] 未扫到红点行")
    return []


async def get_row_by_uid(page: "Page", uid: str) -> dict[str, Any] | None:
    """点开会话后重新取该 uid 最新的摘要文本,不受红点是否已清除影响。

    左栏摘要文字有时滞后于红点/点击动作刷新;点开会话可能已经让红点消失,
    此时若仍用「只认红点」的扫描去重新取摘要,会因为查不到这一行而白等。
    这里不过滤红点,直接按 uid 找这一行当前的 innerText 摘要。
    """
    uid_s = str(uid or "").strip()
    if not uid_s:
        return None
    rows = await _scan(page, only_red_dot=False)
    for r in rows:
        if (r.get("uid") or "").strip() == uid_s:
            return r
    return None
