#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从电视版订阅抽查播放地址：验证能否真正取到视频流。

对每个抽中的站：
  ac=list/detail 取第一集 URL -> 一级 m3u8 -> 二级 m3u8 -> 首个 .ts 分片
  判定可播：拿到 TS 分片(魔数 0x47)，或分片虽加密但 m3u8 带标准 EXT-X-KEY(AES-128)
输出抽查报告 output/tv_play_verify.json
"""
import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request
from urllib.parse import urlsplit

import governance as gov

BASE = os.path.dirname(os.path.abspath(__file__))
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
HD = {"User-Agent": "Mozilla/5.0"}


def q(api, p):
    return api + ("&" if urlsplit(api).query else "?") + p


def fetch(u, t=12):
    r = urllib.request.urlopen(urllib.request.Request(u, headers=HD), timeout=t, context=CTX)
    return r.read(), r.headers


def ents(txt):
    return [l.strip() for l in txt.splitlines() if l.strip() and not l.startswith("#")]


def safe_url(u):
    """中文路径/查询参数做百分号编码，避免 ascii 编码错误。"""
    parts = urllib.parse.urlsplit(u)
    path = urllib.parse.quote(parts.path, safe="/%:@&=+$,;~()*!'-._")
    query = urllib.parse.quote(parts.query, safe="/%:@&=+$,;~()*!'-._")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


def verify_one(name, url, api=""):
    """逐级验证 m3u8；AES-128 密钥与 RESOLUTION 可能出现在任一级，必须逐级收集。"""
    rec = {"name": name, "url": url[:160], "api": str(api or "")[:240],
           "stage": "", "verdict": "", "resolution": "", "quality": ""}
    resolutions = set()

    def collect(text):
        for m in re.finditer(r"RESOLUTION\s*=\s*(\d+)\s*[xX]\s*(\d+)", text or "", re.I):
            w, h = int(m.group(1)), int(m.group(2))
            if 320 <= h <= 4320:
                resolutions.add("%dx%d" % (w, h))

    try:
        url = safe_url(url)
        b, _ = fetch(url)
        t = b.decode("utf-8", "ignore")
        if "#EXTM3U" not in t:
            rec["stage"] = "非m3u8(网页中转)"
            rec["verdict"] = "需播放器二次解析"
            return rec
        collect(t)
        # AES-128 密钥可能声明在任意一级 m3u8，不能只看最后一级
        key = "AES-128" if "EXT-X-KEY:METHOD=AES-128" in t else ""
        e1 = ents(t)
        if not e1:
            rec["stage"] = "一级m3u8空"
            return rec
        lv2 = urllib.parse.urljoin(url, e1[0])
        b2, _ = fetch(safe_url(lv2))
        t2 = b2.decode("utf-8", "ignore")
        collect(t2)
        if "#EXTM3U" in t2:
            e2 = ents(t2)
            seg = urllib.parse.urljoin(lv2, e2[0])
            if "EXT-X-KEY:METHOD=AES-128" in t2:
                key = "AES-128"
        else:
            seg = lv2
        sb, sh = fetch(safe_url(seg))
        ts = sb[:1] == b"\x47"
        rec["stage"] = "TS分片" if ts else ("AES加密分片" if key else "未知分片")
        rec["verdict"] = "可播" if (ts or key) else "存疑"
        rec["seg_bytes"] = len(sb)
        rec["content_type"] = sh.get("Content-Type", "")
        rec["aes_key"] = bool(key)
        if resolutions:
            rec["resolution"] = "|".join(sorted(resolutions))
            tiers = [gov.detect_quality(r)[0] for r in resolutions]
            tiers = [x for x in tiers if x in gov.QUALITY_RANK]
            if tiers:
                rec["quality"] = max(tiers, key=lambda x: gov.QUALITY_RANK[x])
    except Exception as ex:
        rec["stage"] = "FAIL"
        rec["verdict"] = "%s: %s" % (type(ex).__name__, str(ex)[:60])
    return rec


def main():
    with open(os.path.join(BASE, "output", "tv_play_probe.json"), encoding="utf-8") as f:
        probe = json.load(f)
    ok = [r for r in probe["results"] if r["status"] == "PLAYABLE"]
    seen, targets = set(), []
    for r in ok:
        s = r["sample"]
        if ".m3u8" not in s:
            continue
        u = s.split("$", 1)[-1].split("#")[0]
        dom = urllib.parse.urlsplit(u).netloc
        if dom in seen:
            continue
        seen.add(dom)
        targets.append((r["name"], u, r.get("api", "")))
    print("抽查不同播放源数量:", len(targets), flush=True)
    results = [verify_one(n, u, a) for n, u, a in targets]
    from collections import Counter
    summary = dict(Counter(r["verdict"] for r in results))
    qsum = dict(Counter(r.get("quality") for r in results if r.get("quality")))
    out = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
           "checked": len(results), "summary": summary,
           "quality_summary": qsum, "results": results}
    path = os.path.join(BASE, "output", "tv_play_verify.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("=== 统计 ===", summary, flush=True)
    for r in results:
        print("  %-16s %-14s %s" % (r["name"][:16], r["stage"], r["verdict"]), flush=True)
    print("已写出:", path, flush=True)


if __name__ == "__main__":
    main()
