#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 output/status.json 转成 GitHub Actions 运行页可显示的 Markdown 摘要。"""

import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(BASE, "output", "status.json")


def main():
    if not os.path.exists(PATH):
        print("> 未生成 output/status.json（脚本可能在写出前失败）。")
        return
    with open(PATH, encoding="utf-8") as f:
        d = json.load(f)
    t = d.get("totals", {})
    m = d.get("main", {})
    l = d.get("latency_ms", {})

    print("## 本次测活摘要")
    print()
    print("- 更新时间: %s" % d.get("updated", "-"))
    print("- 展开站点: %s" % t.get("expanded_sites", "-"))
    print("- 存活站点: %s（常规 %s / 成人 %s）" % (
        t.get("alive", "-"), t.get("normal_alive", "-"), t.get("adult_alive", "-")))
    print("- 主订阅入选: %s / Top %s" % (m.get("selected", "-"), m.get("top_n", "-")))
    print("- 首页可见真视频池: %s" % m.get("home_visible_pool", "-"))
    print("- 耗时 p50 / p90 / max: %s / %s / %s ms" % (
        l.get("p50", "-"), l.get("p90", "-"), l.get("max", "-")))

    under1 = l.get("under_1s")
    under3 = l.get("under_3s")
    over3 = l.get("over_3s")
    if isinstance(under1, int) and isinstance(under3, int):
        print("- 分布: <1s %s 站，1-3s %s 站，>=3s %s 站" % (
            under1, under3 - under1, over3 if isinstance(over3, int) else "-"))
    else:
        print("- 分布: <1s %s 站，<3s %s 站，>=3s %s 站" % (
            under1 if under1 is not None else "-",
            under3 if under3 is not None else "-",
            over3 if over3 is not None else "-"))

    rank = d.get("rank", [])
    if rank:
        print()
        print("### 主订阅入选前 10")
        print()
        print("| # | 站点 | 耗时 | 类型 | 首页可见 |")
        print("|---:|---|---:|---|---|")
        for i, s in enumerate(rank[:10], 1):
            print("| %d | %s | %s ms | %s | %s |" % (
                i, s.get("name", "-"), s.get("latency_ms", "-"),
                s.get("kind", "-"), "是" if s.get("home_visible") else "否"))


if __name__ == "__main__":
    main()
