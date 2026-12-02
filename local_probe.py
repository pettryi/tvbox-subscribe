#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地测活：读取当前订阅站点，逐个测活并按响应耗时排序输出。

产物：
  local_probe_result.json  完整结果（含 api、说明）
  local_probe_result.csv   按耗时升序的表格，可直接用 Excel 打开
"""

import csv
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import main

BASE = os.path.dirname(os.path.abspath(__file__))
CFG = main.load_config(os.path.join(BASE, "config.json"))


def load_sites():
    sites = []
    normal = os.path.join(BASE, "output", "subscribe_all.json")
    if os.path.exists(normal):
        with open(normal, encoding="utf-8") as f:
            for s in json.load(f).get("sites", []):
                sites.append(dict(s, _adult=False, _group="main"))
    adult = os.path.join(BASE, "..", "tvbox-subscribe-adult", "subscribe.json")
    if os.path.exists(adult):
        with open(adult, encoding="utf-8") as f:
            for s in json.load(f).get("sites", []):
                sites.append(dict(s, _adult=True, _group="adult"))
    return sites


def probe_one(site):
    try:
        ok, note = main.probe_site(site, CFG)
    except Exception as e:
        ok, note = False, "EXC: %s" % e
    return {
        "name": site.get("name", ""),
        "api": site.get("api", ""),
        "group": site.get("_group", ""),
        "ok": bool(ok),
        "kind": site.get("_probe_kind", ""),
        "latency_ms": int(site.get("_latency_ms", 0) or 0),
        "home_visible": bool(site.get("_home_visible")),
        "note": str(note)[:160],
    }


def run():
    sites = load_sites()
    print("本地测活站点数: %d" % len(sites), flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=int(CFG.get("workers", 16))) as ex:
        futures = [ex.submit(probe_one, s) for s in sites]
        for i, fut in enumerate(as_completed(futures), 1):
            results.append(fut.result())
            if i % 20 == 0 or i == len(sites):
                print("进度 %d/%d" % (i, len(sites)), flush=True)

    results.sort(key=lambda r: r["latency_ms"])
    out_json = os.path.join(BASE, "local_probe_result.json")
    out_csv = os.path.join(BASE, "local_probe_result.csv")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump({
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(results),
            "config": {
                "timeout": CFG.get("timeout"),
                "workers": CFG.get("workers"),
                "keyword": CFG.get("keyword"),
                "probe_keywords": CFG.get("probe_keywords"),
            },
            "results": results,
        }, f, ensure_ascii=False, indent=2)
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["排名", "耗时ms", "存活", "类型", "首页可见", "分组", "站点", "API", "说明"])
        for i, r in enumerate(results, 1):
            w.writerow([
                i, r["latency_ms"], "是" if r["ok"] else "否", r["kind"],
                "是" if r["home_visible"] else "否", r["group"],
                r["name"], r["api"], r["note"],
            ])

    print("已写出: %s" % out_json, flush=True)
    print("已写出: %s" % out_csv, flush=True)
    print("--- 最快 20 站 ---", flush=True)
    for i, r in enumerate(results[:20], 1):
        print("%2d. %6dms  %-4s  %-7s  %s" % (
            i, r["latency_ms"], "OK" if r["ok"] else "FAIL",
            r["kind"], r["name"][:26]), flush=True)


if __name__ == "__main__":
    run()
