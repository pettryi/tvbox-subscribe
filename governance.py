#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""订阅治理层：三态判定、跨运行失败记忆、回归熔断、原子写、脚本依赖治理。

纯标准库。设计来源：
  - YiMing918/ym-tvbox merge.py：三态探活（alive/dead/uncertain）、dead 两次确认、
    norm_api/probe_key 归一化、md5 pin 预收集与统一、±20% 回归熔断、原子写。
  - hebijunge/tvbox-config dedup_layers.py / validated_state.py：URL 规范键、
    跨日衰减/连续失败计数；canary_promote.py：闸门与原子写。
  - Lightconer/tvbox-ysc-config update.py：多源主备回退、缓存保留、状态徽章。

本模块不内置任何源地址，也不执行任何爬虫脚本；只做结构与状态治理。
"""
import hashlib
import json
import os
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

HISTORY_SCHEMA = "tvbox.probe/1"

# 剥掉常见的 GitHub 代理前缀，避免同一 raw 地址因镜像前缀不同被当成两个源。
PROXY_PREFIXES = (
    "https://ghproxy.net/https://", "https://gh-proxy.com/https://",
    "https://gh-proxy.com/", "https://github.moeyy.xyz/https://",
    "https://ghp.ci/https://", "https://mirror.ghproxy.com/https://",
    "https://gh.con.sh/https://", "https://gitdl.cn/https://",
    "https://ghfast.top/https://",
)
# 探测参数不参与站点身份；其余参数（token/分组等）保留。
PROBE_PARAMS = {
    "ac", "ids", "at", "pg", "t", "wd", "type", "area", "year",
    "lang", "letter", "state", "version", "by", "order", "search",
}
DNS_DEAD = (
    "name or service not known", "getaddrinfo", "nodename nor servname",
    "no address associated", "name resolution", "nxdomain", "temporary failure in name resolution",
)
DNS_TRANSIENT = ("eai_again", "temporary failure")

# 明确"确认失效"的内容特征（仍需二次确认/跨次累计）；其余失败一律视为不确定。
DEAD_NOTES = (
    "非视频源内容", "json 空壳", "列表无视频字段", "错误响应 code",
    "xml 无视频节点", "响应过短", "空结果", "命中无效页特征: nginx",
)
# 反爬/限流/服务端拒绝：运行节点网络≠用户网络，不能据此删站。
UNCERTAIN_NOTES = (
    "验证码", "verifycode", "captcha", "403", "429", "forbidden",
    "access denied", "请求频繁", "操作频繁", "请稍后再试", "系统繁忙",
    "too many requests", "internal server error", "bad gateway", "服务器错误",
    "命中异常关键词", "请求失败", "timed out", "timeout", "ssl", "tls",
)


def today():
    return time.strftime("%Y-%m-%d")


def strip_proxy(url):
    u = str(url or "").strip()
    low = u.lower()
    for p in PROXY_PREFIXES:
        if low.startswith(p.lower()):
            rest = u[len(p):]
            if not rest.lower().startswith("http"):
                rest = "https://" + rest
            return strip_proxy(rest)
    return u


def canonical_api(url):
    """站点身份键：剥代理 + scheme/host 小写 + 去 www/默认端口/尾斜杠/fragment +
    剥探测参数；path 与 query 大小写保留（区分大小写路径的两个接口不能合并）。"""
    s = strip_proxy(url)
    try:
        p = urlsplit(s)
        if not p.hostname:
            return re.sub(r"/+$", "", s.lower())
        host = p.hostname.lower()
        if host.startswith("www."):
            host = host[4:]
        try:
            port = p.port
        except ValueError:
            port = None
        port_part = ""
        if port and not (p.scheme.lower() == "http" and port == 80) \
                and not (p.scheme.lower() == "https" and port == 443):
            port_part = ":%d" % port
        query = ""
        if p.query:
            kept = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                    if k not in PROBE_PARAMS]
            query = urlencode(kept)
        return p.scheme.lower() + "://" + host + port_part \
            + re.sub(r"/+$", "", p.path) + (("?" + query) if query else "")
    except Exception:
        return re.sub(r"/+$", "", s.lower())


def api_fingerprint(url):
    return hashlib.sha256(canonical_api(url).encode("utf-8", "ignore")).hexdigest()[:16]


def verdict_of(status=0, err="", kind="", note="", ok=False):
    """把一次探测结果归入 alive / dead / uncertain。

    dead 只是候选：调用方必须做同轮二次确认 + 跨运行连续失败计数，才允许剔除。
    """
    if ok:
        return "alive"
    low = ("%s %s" % (note or "", err or "")).lower()
    m = re.search(r"\bHTTP\s+(\d{3})\b", "%s %s" % (note or "", err or ""), re.I)
    if m:
        status = int(m.group(1))
    if any(x in low for x in DNS_TRANSIENT):
        return "uncertain"
    if any(x in low for x in DNS_DEAD):
        return "dead"
    if status in (404, 410):
        return "dead"
    if status in (401, 403, 429) or (isinstance(status, int) and status >= 500):
        return "uncertain"
    if any(x in (note or "") for x in UNCERTAIN_NOTES):
        return "uncertain"
    if any(x in (note or "") for x in DEAD_NOTES):
        return "dead"
    return "uncertain"  # 无法解释的失败一律保留，避免误删


def load_history(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        if isinstance(doc, dict) and doc.get("schema") == HISTORY_SCHEMA \
                and isinstance(doc.get("sites"), dict):
            return doc
    except (OSError, ValueError):
        pass
    return {"schema": HISTORY_SCHEMA, "updated": "", "sites": {}}


def _new_entry():
    return {"dead_streak": 0, "uncertain_streak": 0,
            "last": "", "counted_date": "", "last_date": ""}


def apply_history(sites, history, cfg):
    """按跨运行失败记忆给站点打标；返回统计。

    - alive：清零连续失败
    - dead：同一天只累计一次；达到 fail_limit 才真正剔除
    - uncertain：不累计失败，也不清零（防止抖动源永远不死）
    """
    limit = max(2, int(cfg.get("probe_fail_limit", 2)))
    d = today()
    doc = history.setdefault("sites", {})
    stats = {"alive": 0, "dead": 0, "uncertain": 0, "probation": 0, "excluded": 0}
    for s in sites:
        api = s.get("api") or s.get("url") or ""
        fp = api_fingerprint(api)
        ent = doc.get(fp)
        if not isinstance(ent, dict):
            ent = _new_entry()
            doc[fp] = ent
        v = s.get("_verdict") or "alive"
        s["_fingerprint"] = fp
        s["_dead_streak"] = int(ent.get("dead_streak", 0))
        if v == "alive":
            ent["dead_streak"] = 0
            ent["uncertain_streak"] = 0
            ent["last"] = "alive"
            ent["last_date"] = d
            s["_dead_streak"] = 0
            s["_exclude"] = False
            stats["alive"] += 1
        elif v == "dead":
            if ent.get("counted_date") != d:
                ent["dead_streak"] = int(ent.get("dead_streak", 0)) + 1
                ent["counted_date"] = d
            ent["last"] = "dead"
            ent["last_date"] = d
            s["_dead_streak"] = int(ent["dead_streak"])
            if ent["dead_streak"] >= limit:
                s["_exclude"] = True
                stats["excluded"] += 1
            else:
                s["_verdict"] = "probation"
                s["_probe_kind"] = "probation"
                stats["probation"] += 1
            stats["dead"] += 1
        else:
            ent["uncertain_streak"] = int(ent.get("uncertain_streak", 0)) + 1
            ent["last"] = "uncertain"
            ent["last_date"] = d
            s["_verdict"] = "uncertain"
            s["_probe_kind"] = "uncertain"
            stats["uncertain"] += 1
    history["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return stats


def revoke_today_dead(site, history):
    """同轮二次确认推翻 dead：撤销当天累计，防止一次抖动形成失败记录。"""
    fp = site.get("_fingerprint") or api_fingerprint(site.get("api") or "")
    ent = (history.get("sites") or {}).get(fp)
    if not isinstance(ent, dict):
        return
    if ent.get("counted_date") == today() and int(ent.get("dead_streak", 0)) > 0:
        ent["dead_streak"] = int(ent["dead_streak"]) - 1
    ent["counted_date"] = ""
    ent["last"] = "uncertain"
    site["_verdict"] = "uncertain"
    site["_probe_kind"] = "uncertain"
    site["_exclude"] = False
    site["_dead_streak"] = int(ent.get("dead_streak", 0))


def write_json_atomic(path, obj, expect=None):
    """同目录临时文件 + fsync + 回读校验 + os.replace；失败时旧文件保持不动。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.abspath(path) + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, encoding="utf-8") as f:
            check = json.load(f)
        if expect and not expect(check):
            raise ValueError("written file failed structural check")
        os.replace(tmp, os.path.abspath(path))
        return True, ""
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False, str(e)


def write_text_atomic(path, text):
    """文本报告同样走临时文件+替换，避免半截报告被当作本轮结果。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.abspath(path) + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.abspath(path))
        return True, ""
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False, str(e)


def read_counts(path):
    """读上一版订阅的站点数；文件缺失/损坏返回 0（首次运行不触发骤降熔断）。"""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return len(d.get("sites", [])) if isinstance(d, dict) else 0
    except (OSError, ValueError):
        return 0


def decide_guard(cfg, counts, prev):
    """回归熔断：宁可不更新，也不写坏。返回 {aborted, reasons, ...}。"""
    reasons = []
    ratio = float(cfg.get("guard_regression_ratio", 0.8))
    min_main = int(cfg.get("guard_min_main_sites", 3))
    min_all = int(cfg.get("guard_min_all_sites", 3))
    if counts.get("main", 0) < min_main:
        reasons.append("主订阅 %d < %d" % (counts.get("main", 0), min_main))
    if counts.get("all", 0) < min_all:
        reasons.append("全量订阅 %d < %d" % (counts.get("all", 0), min_all))
    for key, label in (("main", "主订阅"), ("all", "全量订阅")):
        old = int(prev.get(key, 0) or 0)
        new = int(counts.get(key, 0) or 0)
        if old >= min_all and new < old * ratio:
            reasons.append("%s骤降 %d -> %d (< %.0f%%)" % (label, old, new, ratio * 100))
    return {"aborted": bool(reasons), "reasons": reasons,
            "counts": counts, "previous": prev,
            "ratio": ratio, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}


def parse_jar(value):
    """返回 (base, pin)；支持 `url;md5;hex`，其余视为无 pin。"""
    s = str(value or "").strip()
    if not s:
        return "", ""
    parts = s.split(";md5;")
    return parts[0].strip(), (parts[1].strip().lower() if len(parts) > 1 else "")


def govern_scripts(sites, cfg):
    """jar/js 依赖治理：预收集 pin → 同址统一 → 无 pin 继承 → http 无 pin 可剔除。

    不下载、不执行任何 jar/js；只按来源声明做一致性治理。
    """
    stats = {"pins": 0, "unified": 0, "inherited": 0, "dropped": 0, "checked": 0}
    pins = {}
    fields = ("jar", "spider", "spiderUrl")
    for s in sites:
        for field in fields:
            base, pin = parse_jar(s.get(field))
            if base.startswith("http") and pin and base not in pins:
                pins[base] = pin
    stats["pins"] = len(pins)
    for s in sites:
        for field in fields:
            raw = s.get(field)
            base, pin = parse_jar(raw)
            if not base.startswith("http"):
                continue
            stats["checked"] += 1
            known = pins.get(base, "")
            if pin and known and pin != known:
                s[field] = base + ";md5;" + known
                stats["unified"] += 1
            elif not pin and known:
                s[field] = base + ";md5;" + known
                stats["inherited"] += 1
            elif not pin and base.lower().startswith("http://") \
                    and cfg.get("jar_drop_http_unpinned", False):
                s["_exclude"] = True
                stats["dropped"] += 1
    return stats


def build_multi(cfg, subs):
    """多仓订阅：把已生成的产物组织成影视仓「订阅/多仓」格式。"""
    repo = str(cfg.get("repo") or os.environ.get("GITHUB_REPOSITORY")
               or "pettryi/tvbox-subscribe").strip()
    branch = str(cfg.get("branch") or "main")
    base = "https://raw.githubusercontent.com/%s/%s/" % (repo, branch)
    urls = [{"name": name, "url": base + path.lstrip("/")} for name, path in subs]
    return {"urls": urls, "_generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "_note": "多仓索引；单仓内容由同一批测活结果生成"}


def build_badge(count, blocked=False):
    if blocked:
        color, msg = "orange", "熔断保留旧版"
    elif count <= 0:
        color, msg = "red", "0 站可用"
    elif count < 20:
        color, msg = "orange", "%d 站可用" % count
    else:
        color, msg = "green", "%d 站可用" % count
    return {"schemaVersion": 1, "label": "TVBox订阅", "message": msg, "color": color}


def build_mirrors(cfg, files):
    """分发地址候选（未做网络探测，仅生成模板，避免把不可达镜像说成可用）。"""
    repo = str(cfg.get("repo") or os.environ.get("GITHUB_REPOSITORY")
               or "pettryi/tvbox-subscribe").strip()
    branch = str(cfg.get("branch") or "main")
    out = []
    for path, name in files:
        rel = ("%s/%s/%s" % (repo, branch, path.lstrip("/")))
        out.append({
            "name": name, "path": path,
            "candidates": [
                {"channel": "raw", "url": "https://raw.githubusercontent.com/" + rel},
                {"channel": "ghproxy", "url": "https://ghproxy.net/https://raw.githubusercontent.com/" + rel},
                {"channel": "jsdelivr", "url": "https://cdn.jsdelivr.net/gh/%s@%s/%s" % (
                    repo.split("/")[0], branch, path.lstrip("/"))},
            ],
            "verified": False,
        })
    gitee = str(cfg.get("gitee_repo", "") or "").strip()
    if gitee:
        for item in out:
            item["candidates"].append({
                "channel": "gitee",
                "url": "https://gitee.com/%s/raw/%s/%s" % (gitee, branch, item["path"].lstrip("/")),
            })
    return {"updated": time.strftime("%Y-%m-%d %H:%M:%S"), "verified": False,
            "items": out,
            "_note": "候选地址需自行在客户端验证；本工具未探测镜像可达性"}
