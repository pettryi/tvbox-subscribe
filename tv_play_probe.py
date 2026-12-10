#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""电视版订阅「真·可播放」实测。

对每个站执行三步校验，全部通过才判定为可播：
  1) ac=list    -> 返回非空视频列表（有内容，非空栏目）
  2) ac=detail  -> 按第一个视频 id 取详情
  3) vod_play_url -> 含明文 http/https/m3u8 直链（影视仓内置解析即可播，无需 jar）

播放地址性质：
  直链     明文 http/https/m3u8 —— 可播
  需jar    PAN/网盘串等 —— 必须自定义爬虫，电视端不可用
  空       详情无播放地址 —— 不可播
  其他     非 URL 的其它格式 —— 需人工确认

网络失败会重试 2 次，尽量排除本地网络抖动导致的误判。
输出：
  output/tv_play_probe.json
  output/tv_play_probe.csv
"""
import csv
import json
import os
import ssl
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(BASE, "output", "subscribe_tv.json")
OUT_JSON = os.path.join(BASE, "output", "tv_play_probe.json")
OUT_CSV = os.path.join(BASE, "output", "tv_play_probe.csv")

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
HD = {"User-Agent": "Mozilla/5.0"}
TIMEOUT = 10
RETRIES = 2


def q(api, params):
    sep = "&" if urlsplit(api).query else "?"
    return api + sep + params


def get_json(url):
    last = None
    for attempt in range(RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers=HD)
            raw = urllib.request.urlopen(req, timeout=TIMEOUT, context=CTX).read()
            return json.loads(raw)
        except Exception as e:
            last = e
    raise last


def classify(pu, pf):
    if not pu:
        return "空", ""
    head = pu[:120]
    if "http://" in head or "https://" in head or ".m3u8" in head:
        return "直链", head
    if "PAN" in str(pf) or pu.lstrip().startswith("PAN"):
        return "需jar", head
    return "其他", head


def probe(s):
    api = str(s.get("api", "")).rstrip("/")
    name = str(s.get("name", ""))[:24]
    t0 = time.time()
    rec = {"name": name, "api": api, "list": 0, "class": 0,
           "play_kind": "", "sample": "", "note": "", "status": ""}
    try:
        j = get_json(q(api, "ac=list"))
        vods = j.get("list", [])
        rec["list"] = len(vods)
        rec["class"] = len(j.get("class", []))
        if not vods:
            rec["play_kind"] = "无内容"
            rec["status"] = "NO_CONTENT"
            rec["note"] = "列表为空"
            return rec
        vid = vods[0].get("vod_id")
        j2 = get_json(q(api, "ac=detail&ids=%s" % vid))
        v = (j2.get("list") or [{}])[0]
        kind, sample = classify(str(v.get("vod_play_url", "")),
                                str(v.get("vod_play_from", "")))
        rec["play_kind"] = kind
        rec["sample"] = sample
        rec["status"] = "PLAYABLE" if kind == "直链" else "NOT_PLAYABLE"
        rec["note"] = {"直链": "明文直链可播", "需jar": "网盘串需jar",
                       "空": "详情播放地址为空", "其他": "非URL格式"}.get(kind, "")
    except Exception as e:
        rec["status"] = "NETWORK_FAIL"
        rec["note"] = "%s: %s" % (type(e).__name__, str(e)[:60])
    finally:
        rec["latency_ms"] = int((time.time() - t0) * 1000)
    return rec


def main():
    with open(SRC, encoding="utf-8") as f:
        sites = json.load(f)["sites"]
    print("电视版订阅站点数:", len(sites), flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(probe, s) for s in sites]
        for i, fut in enumerate(as_completed(futs), 1):
            results.append(fut.result())
            if i % 10 == 0 or i == len(sites):
                print("进度 %d/%d" % (i, len(sites)), flush=True)

    order = {"PLAYABLE": 0, "NOT_PLAYABLE": 1, "NO_CONTENT": 2, "NETWORK_FAIL": 3}
    results.sort(key=lambda r: (order.get(r["status"], 9), r["latency_ms"]))

    from collections import Counter
    cnt = Counter(r["status"] for r in results)
    payload = {
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "subscribe_tv.json",
        "total": len(results),
        "summary": dict(cnt),
        "results": results,
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["状态", "播放地址性质", "耗时ms", "列表数", "分类数", "站点", "API", "说明", "样本"])
        for r in results:
            w.writerow([r["status"], r["play_kind"], r["latency_ms"], r["list"],
                        r["class"], r["name"], r["api"], r["note"], r["sample"][:100]])

    print("=== 统计 ===", dict(cnt), flush=True)
    for st in ("PLAYABLE", "NOT_PLAYABLE", "NO_CONTENT", "NETWORK_FAIL"):
        grp = [r for r in results if r["status"] == st]
        if not grp:
            continue
        print("\n--- %s (%d) ---" % (st, len(grp)), flush=True)
        for r in grp:
            print("  %-24s %6dms list=%-3d %s" %
                  (r["name"], r["latency_ms"], r["list"], r["note"]), flush=True)
    print("\n已写出:", OUT_JSON, flush=True)
    print("已写出:", OUT_CSV, flush=True)


if __name__ == "__main__":
    main()
