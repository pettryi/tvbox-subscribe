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
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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
            "last": "", "counted_date": "", "last_date": "",
            "history": {}, "decay": {"stage": "active", "streak_days": 0}}


def _day(days_ago=0):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - int(days_ago) * 86400))


def not_pass_streak(entry):
    """从今天往前数连续 not_pass 天数；任一天 pass 即中断（自动回捞）。

    借鉴 hebijunge/validated_state.py 的 apply_decay，但记录的是本工具的
    alive/dead/uncertain 三态映射（alive=pass，其余=not_pass），同日 pass 优先。
    """
    h = entry.get("history") if isinstance(entry, dict) else None
    if not isinstance(h, dict):
        return 0
    n = 0
    for i in range(0, 400):
        v = h.get(_day(i))
        if not v or v == "pass":
            break
        n += 1
    return n


def apply_history(sites, history, cfg):
    """按跨运行失败记忆给站点打标；返回统计。

    - alive：清零连续失败
    - dead：同一天只累计一次；达到 fail_limit 才真正剔除
    - uncertain：不累计失败，也不清零（防止抖动源永远不死）
    - 7 天衰减：连续 N 日 not_pass → watch（默认不进主订阅）→ out（全量也剔除）；
      任一日 alive 立即复位，实现自动回捞。
    """
    limit = max(2, int(cfg.get("probe_fail_limit", 2)))
    d = today()
    decay_on = bool(cfg.get("decay_enabled", True))
    watch_n = max(1, int(cfg.get("decay_watch_after_days", 3)))
    out_n = max(watch_n + 1, int(cfg.get("decay_out_after_days", 7)))
    doc = history.setdefault("sites", {})
    stats = {"alive": 0, "dead": 0, "uncertain": 0, "probation": 0, "excluded": 0,
             "watch": 0, "out": 0, "recovered": 0}
    for s in sites:
        api = s.get("api") or s.get("url") or ""
        fp = api_fingerprint(api)
        ent = doc.get(fp)
        if not isinstance(ent, dict):
            ent = _new_entry()
            doc[fp] = ent
        if not isinstance(ent.get("history"), dict):
            ent["history"] = {}
        v = s.get("_verdict") or "alive"
        s["_fingerprint"] = fp
        s["_dead_streak"] = int(ent.get("dead_streak", 0))
        prev_stage = str((ent.get("decay") or {}).get("stage") or "active")
        if v == "alive":
            ent["history"][d] = "pass"
            ent["dead_streak"] = 0
            ent["uncertain_streak"] = 0
            ent["last"] = "alive"
            ent["last_date"] = d
            s["_dead_streak"] = 0
            s["_exclude"] = False
            s["_decay_watch"] = False
            stats["alive"] += 1
            if prev_stage in ("watch", "out"):
                stats["recovered"] += 1
        elif v == "dead":
            if ent["history"].get(d) != "pass":
                ent["history"][d] = "not_pass"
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
            if ent["history"].get(d) != "pass":
                ent["history"][d] = "not_pass"
            ent["uncertain_streak"] = int(ent.get("uncertain_streak", 0)) + 1
            ent["last"] = "uncertain"
            ent["last_date"] = d
            s["_verdict"] = "uncertain"
            s["_probe_kind"] = "uncertain"
            stats["uncertain"] += 1

        # 跨日衰减：与连续失败计数叠加，独立生效。
        # 只保留最近 30 天记录，避免 history 无限膨胀。
        for old in sorted(ent["history"])[:-30]:
            ent["history"].pop(old, None)
        if decay_on:
            streak = not_pass_streak(ent)
            if streak >= out_n:
                stage = "out"
                s["_exclude"] = True
            elif streak >= watch_n:
                stage = "watch"
                s["_decay_watch"] = True
            else:
                stage = "active"
            ent["decay"] = {"stage": stage, "streak_days": streak,
                            "watch_after_days": watch_n, "out_after_days": out_n}
            if stage != "active":
                stats[stage] += 1
        else:
            ent["decay"] = {"stage": "active", "streak_days": 0}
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
    h = ent.setdefault("history", {})
    if h.get(today()) != "pass":
        h[today()] = "not_pass"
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


def build_yingcang_multi(cfg, main_path, all_path, tv_path):
    """影视仓专用多仓订阅：只列影视仓/标准 TVBox 能直接加载的标准 JSON 单仓。

    设计约束（来自影视仓多仓加载规则）：
      - 格式必须是纯 {"urls":[{"name","url"}]}，子节点只能是单仓（含 sites），
        禁止套娃：绝不能指向另一个多仓索引本身。
      - 不收成人仓（独立仓库分发）、不收画质空池、不收重复客户端副本、
        不收猫影视 csp/jar 分组（影视仓加载不了需 jar 的站）。
      - 影视仓按 urls 顺序取第一个成功加载的仓，故把最稳的电视纯净版放第一。
      - 只输出 urls 一个字段，避免非标准顶层字段让部分客户端解析异常。

    main_path/all_path/tv_path 均为仓库内相对路径（调用方用 _rel 处理过）。
    """
    repo = str(cfg.get("repo") or os.environ.get("GITHUB_REPOSITORY")
               or "pettryi/tvbox-subscribe").strip()
    branch = str(cfg.get("branch") or "main")
    base = "https://raw.githubusercontent.com/%s/%s/" % (repo, branch)

    def _url(p):
        return base + str(p or "").replace("\\", "/").lstrip("/")

    urls = []
    if tv_path:
        urls.append({"name": "电视纯净版(推荐)", "url": _url(tv_path)})
    if main_path:
        top = int(cfg.get("main_top_n", 60) or 0)
        urls.append({"name": "主订阅Top%d(快速)" % top if top else "主订阅(快速)",
                     "url": _url(main_path)})
    if all_path:
        urls.append({"name": "全量订阅(备用)", "url": _url(all_path)})
    return {"urls": urls}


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
                # jsDelivr 的 GitHub 源格式必须是 gh/<owner>/<repo>@<branch>/<path>，
                # 只取 owner（旧写法 repo.split("/")[0]）会漏掉仓库名导致 HTTP 400。
                {"channel": "jsdelivr", "url": "https://cdn.jsdelivr.net/gh/%s@%s/%s" % (
                    repo.strip("/"), branch, path.lstrip("/"))},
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
            "_note": "分发地址候选；是否实测可达见 probe 字段"}


# ---------------- 画质证据（不下载视频、不依赖 ffprobe） ----------------
QUALITY_RANK = {"4k": 4, "1080p": 3, "720p": 2, "sd": 1}
# 只认明确分辨率数字或公认档位名；"HD/高清/超清"这类泛指词不算证据，
# 否则站名里带 HD 就会被误分到 720P（在线验证时已发现该误判）。
QUALITY_PATTERNS = (
    (re.compile(r"(?i)(2160\s*p?|4\s*k\b|uhd|超高清)"), "4k"),
    (re.compile(r"(?i)(1080\s*p?|full\s*hd|fhd|蓝光)"), "1080p"),
    (re.compile(r"(?i)(720\s*p?|1280\s*[xX]\s*720)"), "720p"),
    (re.compile(r"(?i)(480\s*p?|标清)"), "sd"),
)
_QUALITY_FIELDS = ("vod_remarks", "vod_class", "vod_tag", "vod_name",
                   "remarks", "class", "tag", "name", "title", "desc")


def detect_quality(text):
    """从文本/分辨率标注推断最高画质档，返回 (tier, 证据片段)。

    找不到证据返回 ("","")，绝不靠猜建池——与 hebijunge「4K 复测无 2160p
    暂不建池」保持同一原则。证据片段截断，避免把整段内容写进产物。
    """
    s = str(text or "")
    if not s:
        return "", ""
    hits = []
    for pat, tier in QUALITY_PATTERNS:
        m = pat.search(s)
        if m:
            hits.append((tier, m.group(0)))
    if not hits:
        return "", ""
    tier, token = max(hits, key=lambda x: QUALITY_RANK[x[0]])
    return tier, token[:40]


def quality_from_body(body, max_items=20):
    """从测活响应里提取画质证据：优先结构化字段，回退原文片段。"""
    text = str(body or "")[:200000]
    if not text:
        return "", ""
    frags = []
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if data is not None:
        stack, seen = [data], 0
        while stack and seen < max_items:
            cur = stack.pop(0)
            if isinstance(cur, dict):
                for k in _QUALITY_FIELDS:
                    v = cur.get(k)
                    if isinstance(v, (str, int, float)) and str(v):
                        frags.append(str(v)[:120])
                for v in cur.values():
                    if isinstance(v, (list, dict)):
                        stack.append(v)
            elif isinstance(cur, list):
                for v in cur[:max_items]:
                    if isinstance(v, (dict, list)):
                        stack.append(v)
            seen += 1
    if not frags:
        # 非 JSON（如 XML/文本）：只用有限片段，避免误命中无关内容
        frags.append(text[:3000])
    return detect_quality(" ".join(frags)[:8000])


def quality_map_from_play_verify(path):
    """读取播放抽查报告，按站点 api 指纹汇总实测画质证据。"""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return out
    for r in (doc.get("results") or []):
        if not isinstance(r, dict) or r.get("verdict") != "可播":
            continue
        tier = str(r.get("quality") or "")
        api = str(r.get("api") or "")
        if tier in QUALITY_RANK and api:
            out[canonical_api(api)] = tier
    return out


def build_quality_versions(cfg, full_sub, quality_by_id):
    """按实测/标注证据生成画质池；无证据的档位只记原因，不造假池。

    quality_by_id: {id(site_obj): {"tier": ..., "evidence": ...}}
    full_sub 的 sites 与测活站点是同一批对象引用，故 id 可直接关联。
    """
    tiers = list(cfg.get("quality_pools") or ["4k", "1080p", "720p", "sd"])
    min_sites = max(1, int(cfg.get("quality_pool_min_sites", 1)))
    qdir = str(cfg.get("quality_output_dir") or "output/quality").rstrip("/")
    index = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"), "pools": {},
             "_note": "画质证据来自测活响应的分辨率标注或播放抽查 HLS RESOLUTION；无证据不建池"}
    outputs = []
    base = dict(full_sub or {})
    base.pop("sites", None)
    base.pop("_maintainer", None)
    for tier in tiers:
        picked, evidence = [], []
        for s in (full_sub or {}).get("sites", []):
            info = quality_by_id.get(id(s)) or {}
            if info.get("tier") != tier:
                continue
            picked.append(s)
            if len(evidence) < 5 and info.get("evidence"):
                evidence.append({"name": s.get("name", ""), "evidence": info["evidence"]})
        if len(picked) < min_sites:
            index["pools"][tier] = {"count": 0, "path": "",
                                    "reason": "证据不足（需 >= %d 站）" % min_sites}
            continue
        path = "%s/subscribe_%s.json" % (qdir, tier)
        doc = dict(base)
        doc["sites"] = picked
        doc["_maintainer"] = {"quality": tier, "site_count": len(picked),
                              "updated": index["updated"],
                              "evidence": "响应标注/播放抽查；非逐帧测分辨率"}
        outputs.append((path, doc))
        index["pools"][tier] = {"count": len(picked), "path": path,
                                "evidence_sample": evidence}
    outputs.append(("%s/index.json" % qdir, index))
    return outputs, index


def build_client_versions(cfg, main_sub, full_sub):
    """按客户端生态生成配置：TVBox 系共用单仓；猫影视只收 spider/csp。"""
    clients = [str(x) for x in (cfg.get("clients") or ["tvbox", "yingcang", "fongmi", "ok"]) if str(x)]
    outdir = str(cfg.get("client_output_dir") or "output/clients").rstrip("/")
    outputs, index = [], {"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "clients": {}, "_note": "同一批测活结果派生；未做真机兼容测试"}
    for c in clients:
        doc = dict(main_sub or {})
        doc["_maintainer"] = dict((main_sub or {}).get("_maintainer") or {})
        doc["_maintainer"]["client"] = c
        path = "%s/%s/video-recommended.json" % (outdir, c)
        outputs.append((path, doc))
        index["clients"][c] = {"recommended": path,
                               "count": len(doc.get("sites", [])),
                               "note": "TVBox 单仓兼容；未做真机验证"}
    if cfg.get("catvod_enabled", True):
        groups = {}
        skipped = 0
        for s in (full_sub or {}).get("sites", []):
            api = str(s.get("api") or s.get("url") or "")
            spider = bool(str(s.get("type")) == "3" or api.startswith(("csp_", "js")))
            jar = str(s.get("jar") or "")
            if not spider or not jar:
                skipped += 1
                continue
            groups.setdefault(jar, []).append(s)
        cat = {"groups": [], "skipped_no_spider_jar": skipped}
        base = dict(full_sub or {})
        base.pop("sites", None)
        base.pop("_maintainer", None)
        for jar, sites in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            h = hashlib.sha1(jar.encode("utf-8", "ignore")).hexdigest()[:8]
            path = "%s/catvod/catvod-%s.json" % (outdir, h)
            doc = dict(base)
            doc["spider"] = jar
            doc["sites"] = sites
            outputs.append((path, doc))
            cat["groups"].append({"path": path, "count": len(sites),
                                  "jar": jar[:160]})
        outputs.append(("%s/catvod/index.json" % outdir, cat))
        index["catvod"] = {"groups": len(cat["groups"]),
                           "sites": sum(g["count"] for g in cat["groups"]),
                           "skipped_no_spider_jar": skipped}
    outputs.append(("%s/index.json" % outdir, index))
    return outputs, index


def probe_mirrors(cfg, index):
    """对分发候选做轻量可达性探测（stdlib，短超时，不下载完整文件）。

    只改状态字段，不把不可达地址伪装成可用；开关关闭时原样返回。
    """
    stats = {"enabled": False, "checked": 0, "reachable": 0, "failed": 0}
    if not cfg.get("mirror_probe", True):
        if isinstance(index, dict):
            index["probe"] = stats
        return stats
    stats["enabled"] = True
    timeout = max(1, int(cfg.get("mirror_probe_timeout", 3)))
    workers = max(1, int(cfg.get("mirror_probe_workers", 4)))
    max_total = max(1, int(cfg.get("mirror_probe_max", 24)))
    allow = set(cfg.get("mirror_probe_channels") or [])
    tasks = []
    for item in (index or {}).get("items", []):
        for c in item.get("candidates", []):
            if allow and c.get("channel") not in allow:
                continue
            tasks.append((item, c))
    tasks = tasks[:max_total]
    stats["checked"] = len(tasks)

    def check(pair):
        _item, c = pair
        t0 = time.time()
        code, ok = 0, False
        try:
            req = urllib.request.Request(c["url"], headers={
                "User-Agent": str(cfg.get("user_agent") or "Mozilla/5.0")},
                method=str(cfg.get("mirror_probe_method") or "GET"))
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 0) or 0)
                ok = (code == 200 or code == 0) and bool(resp.read(256))
        except urllib.error.HTTPError as e:
            code = int(e.code)
        except Exception:
            pass
        c["reachable"] = ok
        c["status"] = code
        c["latency_ms"] = int(round((time.time() - t0) * 1000))
        c["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return ok

    if tasks:
        with ThreadPoolExecutor(max_workers=min(workers, len(tasks))) as ex:
            for ok in ex.map(check, tasks):
                if ok:
                    stats["reachable"] += 1
                else:
                    stats["failed"] += 1
    for item in (index or {}).get("items", []):
        good = [c for c in item.get("candidates", []) if c.get("reachable")]
        item["verified"] = bool(good)
        item["best_channel"] = (good[0].get("channel") if good else "")
    index["verified"] = any(i.get("verified") for i in (index or {}).get("items", []))
    index["probe"] = stats
    index["_note"] = "实测候选可达性；未测的通道保留原样，verified 仅代表本轮"
    return stats

