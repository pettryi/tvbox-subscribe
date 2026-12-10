#!/usr/bin/env python3
"""从主订阅生成「电视版纯净订阅」。

根因：电视版影视仓会尝试加载每个站点的 spider(jar/zip) 字段做播放解析增强，
电视端加载失败就直接报「jar加载失败 请更换接口」或卡成 time out；
categories 字段会让影视仓显示硬编码栏目，但源本身需 jar 解析时栏目下无内容。

处理：
  1) 只保留 type=1 标准 JSON CMS 站（api.php/provide/vod），影视仓内置解析即可出列表
  2) 剥离每个站点的 spider / spiderUrl 字段（避免加载 jar）
  3) 剥离 categories 字段（避免硬编码空栏目，让影视仓从 API 读真实分类）
  4) 清空全局 spider（去除 ./ztha.jar 这类相对路径 jar）
  5) 保留其余字段（api/name/searchable/quickSearch/filterable 等）
"""
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))

# 播放地址不是明文 http/m3u8、必须靠自定义 jar 解析的站。
# 典型特征：vod_play_from=PAN1、vod_play_url 为 "PAN1-xxxx" 网盘串，
# 对应 spider 是第三方网盘托管的 zip（如 kstore.dev 的「分享者」）。
# 电视端无法加载这类 jar，剥离 spider 后必然「有栏目无内容」，故直接剔除。
TV_PAN_ONLY_EXCLUDE = {"💝分享迷你"}


def main():
    src = os.path.join(BASE, "output", "subscribe.json")
    dst = os.path.join(BASE, "output", "subscribe_tv.json")
    if len(sys.argv) >= 3:
        src, dst = sys.argv[1], sys.argv[2]

    with open(src, encoding="utf-8") as f:
        sub = json.load(f)

    sites = sub.get("sites", [])
    kept, dropped = [], []
    used_keys = set()
    for s in sites:
        if str(s.get("type")) != "1":
            dropped.append((s.get("name"), "type=%s 非标准CMS" % s.get("type")))
            continue
        if str(s.get("name") or "").strip() in TV_PAN_ONLY_EXCLUDE:
            dropped.append((s.get("name"), "网盘源/必须jar解析，电视端不可用"))
            continue
        api = str(s.get("api") or "")
        if "at/xml" in api.lower() or api.lower().endswith("/xml/"):
            dropped.append((s.get("name"), "XML接口"))
            continue
        # 假站：api 指向静态 json/txt 而非 CMS 采集接口，点开必然空白
        if api.split("?")[0].rstrip("/").lower().endswith((".json", ".txt")):
            dropped.append((s.get("name"), "api 指向静态文件，非 CMS 采集接口"))
            continue
        clean = dict(s)
        for k in ("spider", "spiderUrl", "jar", "categories", "_leaf_spider"):
            clean.pop(k, None)
        # 去掉 csp_ key 前缀：站点不需要 jar，避免改版客户端按 key 误判为爬虫源
        key = str(clean.get("key") or "")
        low = key.lower()
        if low.startswith("csp_"):
            new = key[8:] if low.startswith("csp_xml_") else key[4:]
            new = new.strip() or key
            if new != key and new not in used_keys:
                clean["key"] = new
        used_keys.add(str(clean.get("key") or ""))
        kept.append(clean)

    out = dict(sub)
    out["spider"] = ""          # 全局 jar 清空
    out["sites"] = kept
    info = dict(out.get("_maintainer", {}))
    info["note"] = "电视版纯净订阅：仅标准CMS直连站，已剥离spider/categories"
    info["tv_clean"] = True
    info["source_site_count"] = len(sites)
    out["_maintainer"] = info

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print("源站点: %d" % len(sites))
    print("保留(type=1 CMS, 已剥离spider/categories): %d" % len(kept))
    print("剔除: %d" % len(dropped))
    for name, why in dropped:
        print("   - %s (%s)" % (str(name)[:24], why))
    print("全局 spider: 已清空")
    print("已写出: %s" % dst)


if __name__ == "__main__":
    main()
