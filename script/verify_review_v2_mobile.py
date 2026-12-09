# -*- coding: utf-8 -*-
"""复习 v2 页面（/review/v2）移动端适配的端到端验证脚本。

对若干视口宽度截图，并检查「横向溢出」「文字竖排挤压」两类典型移动端问题；
再在手机视口下走通一场复习会话（进会话 → 评分 → 完成）确认交互可用。

用法：
    uv run python -X utf8 script/verify_review_v2_mobile.py [--base URL] [--out DIR]

只读验证（评分会真实提交到后端，但用的是页面自己的接口，与手工复习无异）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

VIEWPORTS = [
    ("mobile-360", 360, 780),
    ("mobile-412", 412, 915),
    ("tablet-768", 768, 1024),
    ("desktop-1440", 1440, 900),
]


def overflow_report(page) -> dict:
    """返回页面级横向溢出与关键元素是否被压缩/竖排的信息。"""
    return page.evaluate(
        """() => {
        const doc = document.documentElement;
        const out = {
          viewport: {w: window.innerWidth, h: window.innerHeight},
          scrollW: doc.scrollWidth, clientW: doc.clientWidth,
          horizontalOverflow: doc.scrollWidth > doc.clientWidth + 1,
        };
        const pick = (sel) => {
          const el = document.querySelector(sel);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          return {w: Math.round(r.width), h: Math.round(r.height),
                  overflowX: cs.overflowX, display: cs.display};
        };
        out.header = pick("header.top");
        out.topActions = pick(".top-actions");
        out.statsBar = pick(".stats-bar");
        out.sidebar = pick("#sidebar");
        out.main = pick("#main");
        out.examplePanel = pick(".example-panel");
        // 检查「竖排挤压」：按钮/统计项高度远大于宽度即视为被压成竖条
        const squeezed = [];
        document.querySelectorAll(".top-actions .btn-ghost, .stat, .list-btn").forEach(el => {
          const r = el.getBoundingClientRect();
          if (r.width > 0 && r.height > r.width * 1.6) {
            squeezed.push({text: (el.textContent || "").trim().slice(0, 10),
                           w: Math.round(r.width), h: Math.round(r.height)});
          }
        });
        out.squeezedElements = squeezed;
        return out;
      }"""
    )


def session_flow(page, base: str) -> dict:
    """在当前页面走一场复习会话：进入 → 首卡渲染 → 评分若干张 → 结束。"""
    result = {"entered": False, "cardShown": False, "rated": 0, "finished": False, "error": None}
    try:
        page.goto(base + "/review/v2", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        # 页面 init 会自动 startActiveSession；等会话态出现
        active = page.locator("#state-active:not(.hidden)")
        try:
            active.wait_for(timeout=8000)
            result["entered"] = True
        except Exception:
            # 没到期词时是 idle + 「立即复习（提前）」按钮
            early = page.locator("#btn-start:not(.hidden)")
            if early.count():
                early.click()
                page.wait_for_timeout(1500)
                result["entered"] = page.locator("#state-active:not(.hidden)").count() > 0
        if not result["entered"]:
            result["error"] = "会话未进入（无到期词且无提前复习按钮）"
            return result
        # 首卡词渲染
        page.wait_for_function("document.getElementById('c-word').textContent.trim() !== '–' && document.getElementById('c-word').textContent.trim() !== ''", timeout=10000)
        result["cardShown"] = True
        # 连续评分，最多 5 张，观察进度推进
        for _ in range(5):
            if page.locator("#state-active").evaluate("el => el.classList.contains('hidden')"):
                break
            before = page.locator("#progress-text").inner_text()
            page.locator("#btn-remember").click()
            page.wait_for_timeout(1200)
            after = page.locator("#progress-text").inner_text()
            if after != before:
                result["rated"] += 1
            else:
                break
        result["finished"] = result["rated"] > 0
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:4080")
    parser.add_argument("--out", default="data/e2e_review_v2")
    parser.add_argument("--skip-flow", action="store_true", help="只截图不跑会话交互")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%H%M%S")

    failures: list[str] = []
    summary: dict = {"base": args.base, "viewports": {}, "flow": None}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium", headless=True)
        for name, w, h in VIEWPORTS:
            ctx = browser.new_context(viewport={"width": w, "height": h},
                                      device_scale_factor=2, is_mobile=w < 700,
                                      has_touch=w < 700)
            page = ctx.new_page()
            page.goto(args.base + "/review/v2", wait_until="domcontentloaded")
            page.wait_for_timeout(2500)  # 等统计/侧栏/首卡
            shot = out_dir / f"{name}-{stamp}.png"
            page.screenshot(path=str(shot), full_page=True)
            report = overflow_report(page)
            summary["viewports"][name] = report
            if report["horizontalOverflow"]:
                failures.append(f"{name}: 横向溢出 scrollW={report['scrollW']} > clientW={report['clientW']}")
            if report["squeezedElements"]:
                failures.append(f"{name}: 竖排挤压元素 {report['squeezedElements']}")
            print(f"[{name}] overflow={report['horizontalOverflow']} squeezed={len(report['squeezedElements'])} shot={shot.name}")
            ctx.close()

        if not args.skip_flow:
            ctx = browser.new_context(viewport={"width": 412, "height": 915},
                                      device_scale_factor=2, is_mobile=True, has_touch=True)
            page = ctx.new_page()
            flow = session_flow(page, args.base)
            summary["flow"] = flow
            page.screenshot(path=str(out_dir / f"flow-mobile-{stamp}.png"), full_page=True)
            if not flow["cardShown"]:
                failures.append("flow: 首卡未渲染")
            if flow["error"]:
                failures.append(f"flow: {flow['error']}")
            print(f"[flow] {json.dumps(flow, ensure_ascii=False)}")
            ctx.close()
        browser.close()

    (out_dir / f"summary-{stamp}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if failures:
        print("FAIL:", *failures, sep="\n  ")
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
