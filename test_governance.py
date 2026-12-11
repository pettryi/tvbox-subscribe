#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""治理层离线回归测试（纯标准库 unittest，无网络请求）。

运行：python -m unittest -v test_governance
"""
import json
import os
import tempfile
import unittest

import governance as gov
import main as app

CFG = {"probe_fail_limit": 2, "jar_drop_http_unpinned": False}


class TestYingcangMulti(unittest.TestCase):
    def test_only_std_single_warehouse_no_nesting(self):
        cfg = {"repo": "pettryi/tvbox-subscribe", "branch": "main", "main_top_n": 60}
        doc = gov.build_yingcang_multi(cfg, "output/subscribe.json",
                                       "output/subscribe_all.json", "output/subscribe_tv.json")
        self.assertEqual(list(doc.keys()), ["urls"], "影视仓多仓只能有 urls 一个字段")
        self.assertEqual(len(doc["urls"]), 3)
        # 顺序：电视纯净版最稳，必须第一
        self.assertIn("电视纯净版", doc["urls"][0]["name"])
        # 全部指向单仓 subscribe_*.json，不含成人仓/多仓/画质池/客户端副本
        for u in doc["urls"]:
            self.assertTrue(u["url"].endswith(".json"))
            self.assertIn("/main/output/subscribe", u["url"])
            self.assertNotIn("multi", u["url"])
            self.assertNotIn("adult", u["url"])
            self.assertNotIn("quality", u["url"])
            self.assertNotIn("clients", u["url"])
        # 标准影视仓多仓：每个 item 只有 name/url，不能套娃
        for u in doc["urls"]:
            self.assertEqual(set(u.keys()), {"name", "url"})

    def test_no_tv_when_missing(self):
        cfg = {"repo": "pettryi/tvbox-subscribe", "branch": "main"}
        doc = gov.build_yingcang_multi(cfg, "output/subscribe.json", "output/subscribe_all.json", "")
        self.assertEqual(len(doc["urls"]), 2)
        self.assertIn("主订阅", doc["urls"][0]["name"])


class TestCanonical(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(
            gov.canonical_api("http://WWW.Example.com:80/API/Vod/?ac=list&pg=1&token=abc#frag"),
            "http://example.com/API/Vod?token=abc")

    def test_proxy_strip(self):
        raw = "https://ghproxy.net/https://raw.githubusercontent.com/pettryi/tvbox-subscribe/main/output/subscribe.json"
        self.assertEqual(
            gov.canonical_api(raw),
            "https://raw.githubusercontent.com/pettryi/tvbox-subscribe/main/output/subscribe.json")

    def test_path_case_matters(self):
        a = gov.canonical_api("https://x.com/API/vod/")
        b = gov.canonical_api("https://x.com/api/vod/")
        self.assertNotEqual(a, b)

    def test_main_site_key_follows_canonical(self):
        self.assertEqual(app.site_key({"api": "https://x.com/API/vod/?ac=list"}),
                         gov.canonical_api("https://x.com/API/vod/"))


class TestVerdict(unittest.TestCase):
    def test_alive(self):
        self.assertEqual(gov.verdict_of(200, "", "vod", "有效视频源", True), "alive")

    def test_http_status(self):
        self.assertEqual(gov.verdict_of(404, "", "invalid", "HTTP 404: 页面不存在", False), "dead")
        self.assertEqual(gov.verdict_of(410, "", "invalid", "HTTP 410", False), "dead")
        self.assertEqual(gov.verdict_of(403, "", "invalid", "HTTP 403: forbidden", False), "uncertain")
        self.assertEqual(gov.verdict_of(429, "", "error", "HTTP 429: too many requests", False), "uncertain")
        self.assertEqual(gov.verdict_of(503, "", "error", "HTTP 503: bad gateway", False), "uncertain")

    def test_dns(self):
        self.assertEqual(gov.verdict_of(0, "Temporary failure in name resolution", "error", "请求失败", False), "uncertain")
        self.assertEqual(gov.verdict_of(0, "Name or service not known", "error", "请求失败", False), "dead")

    def test_content(self):
        self.assertEqual(gov.verdict_of(200, "", "invalid", "内容校验失败: 非视频源内容(1024 字节)", False), "dead")
        self.assertEqual(gov.verdict_of(200, "", "error", "命中异常关键词: 访问频繁", False), "uncertain")
        self.assertEqual(gov.verdict_of(0, "timed out", "error", "请求失败", False), "uncertain")


class TestHistory(unittest.TestCase):
    def _site(self, api, verdict):
        return {"api": api, "_verdict": verdict, "_probe_kind": verdict}

    def test_same_day_count_once(self):
        h = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        s = self._site("https://a.com/api.php/vod/", "dead")
        gov.apply_history([s], h, CFG)
        first = s["_dead_streak"]
        s2 = self._site("https://a.com/api.php/vod/", "dead")
        gov.apply_history([s2], h, CFG)
        self.assertEqual(first, 1)
        self.assertEqual(s2["_dead_streak"], 1)
        self.assertFalse(s2.get("_exclude"))

    def test_two_days_then_exclude(self):
        h = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        api = "https://b.com/api.php/vod/"
        gov.apply_history([self._site(api, "dead")], h, CFG)
        h["sites"][gov.api_fingerprint(api)]["counted_date"] = "2026-12-09"
        s = self._site(api, "dead")
        st = gov.apply_history([s], h, CFG)
        self.assertEqual(s["_dead_streak"], 2)
        self.assertTrue(s["_exclude"])
        self.assertEqual(st["excluded"], 1)

    def test_alive_resets(self):
        h = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        api = "https://c.com/api.php/vod/"
        gov.apply_history([self._site(api, "dead")], h, CFG)
        s = self._site(api, "alive")
        gov.apply_history([s], h, CFG)
        self.assertEqual(s["_dead_streak"], 0)

    def test_uncertain_does_not_reset(self):
        h = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        api = "https://d.com/api.php/vod/"
        gov.apply_history([self._site(api, "dead")], h, CFG)
        s = self._site(api, "uncertain")
        gov.apply_history([s], h, CFG)
        self.assertEqual(s["_dead_streak"], 1)
        self.assertEqual(s["_verdict"], "uncertain")

    def test_revoke(self):
        h = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        s = self._site("https://e.com/api.php/vod/", "dead")
        gov.apply_history([s], h, CFG)
        gov.revoke_today_dead(s, h)
        self.assertEqual(s["_dead_streak"], 0)
        self.assertEqual(s["_verdict"], "uncertain")


class TestGuard(unittest.TestCase):
    def test_first_run_ok(self):
        g = gov.decide_guard(CFG, {"main": 40, "all": 80}, {"main": 0, "all": 0})
        self.assertFalse(g["aborted"])

    def test_empty_main_aborts(self):
        g = gov.decide_guard(CFG, {"main": 0, "all": 80}, {"main": 0, "all": 0})
        self.assertTrue(g["aborted"])

    def test_regression_aborts(self):
        g = gov.decide_guard(CFG, {"main": 50, "all": 120}, {"main": 80, "all": 150})
        self.assertTrue(g["aborted"])
        self.assertTrue(any("骤降" in r for r in g["reasons"]))

    def test_small_dip_passes(self):
        g = gov.decide_guard(CFG, {"main": 78, "all": 148}, {"main": 80, "all": 150})
        self.assertFalse(g["aborted"])


class TestAtomic(unittest.TestCase):
    def test_atomic_write(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "subscribe.json")
            ok, _ = gov.write_json_atomic(p, {"sites": [1, 2]}, expect=lambda x: isinstance(x, dict) and "sites" in x)
            self.assertTrue(ok)
            with open(p, encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)["sites"]), 2)

    def test_bad_payload_keeps_old(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "subscribe.json")
            with open(p, "w", encoding="utf-8") as f:
                f.write('{"sites":[1,2,3]}')
            ok, _ = gov.write_json_atomic(p, {"broken": True},
                                          expect=lambda x: isinstance(x.get("sites"), list))
            self.assertFalse(ok)
            with open(p, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["sites"], [1, 2, 3])
            self.assertFalse(os.path.exists(p + ".tmp"))

    def test_read_counts_missing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(gov.read_counts(os.path.join(d, "none.json")), 0)


class TestScripts(unittest.TestCase):
    def test_pin_unify_and_inherit(self):
        sites = [
            {"jar": "https://j.com/a.jar;md5;aaaa"},
            {"jar": "https://j.com/a.jar;md5;bbbb"},
            {"jar": "https://j.com/a.jar"},
        ]
        st = gov.govern_scripts(sites, CFG)
        self.assertEqual(st["pins"], 1)
        self.assertEqual(sites[1]["jar"], "https://j.com/a.jar;md5;aaaa")
        self.assertEqual(sites[2]["jar"], "https://j.com/a.jar;md5;aaaa")

    def test_http_unpinned_drop_only_when_enabled(self):
        s = {"jar": "http://j.com/a.jar"}
        gov.govern_scripts([s], {"jar_drop_http_unpinned": False})
        self.assertFalse(s.get("_exclude"))
        s2 = {"jar": "http://j.com/a.jar"}
        st = gov.govern_scripts([s2], {"jar_drop_http_unpinned": True})
        self.assertTrue(s2["_exclude"])
        self.assertEqual(st["dropped"], 1)


class TestProducts(unittest.TestCase):
    def test_multi_badge_mirrors(self):
        cfg = {"repo": "pettryi/tvbox-subscribe", "branch": "main", "gitee_repo": ""}
        m = gov.build_multi(cfg, [("主订阅", "output/subscribe.json")])
        self.assertEqual(len(m["urls"]), 1)
        self.assertIn("pettryi/tvbox-subscribe/main/output/subscribe.json", m["urls"][0]["url"])
        self.assertEqual(gov.build_badge(80)["color"], "green")
        self.assertEqual(gov.build_badge(0)["color"], "red")
        self.assertEqual(gov.build_badge(10, blocked=True)["color"], "orange")
        mirrors = gov.build_mirrors(cfg, [("output/subscribe.json", "主订阅")])
        channels = [c["channel"] for c in mirrors["items"][0]["candidates"]]
        self.assertEqual(channels, ["raw", "ghproxy", "jsdelivr"])
        self.assertFalse(mirrors["verified"])
        # jsDelivr 必须带完整 owner/repo，只取 owner 会 400
        jsd = next(c["url"] for c in mirrors["items"][0]["candidates"]
                   if c["channel"] == "jsdelivr")
        self.assertIn("gh/pettryi/tvbox-subscribe@main/", jsd)

    def test_multi_excludes_adult_by_default(self):
        """成人订阅只同步独立仓；公开多仓默认不列，避免必然 404 的死链。"""
        cfg = {"repo": "pettryi/tvbox-subscribe", "branch": "main"}
        subs_with_adult = [("主订阅", "output/subscribe.json"),
                           ("成人订阅", "output/subscribe_adult.json")]
        default = gov.build_multi(cfg, [s for s in subs_with_adult
                                        if not (s[0] == "成人订阅"
                                                and not cfg.get("multi_include_adult", False))])
        self.assertEqual(len(default["urls"]), 1)
        self.assertNotIn("成人", " ".join(u["name"] for u in default["urls"]))
        enabled = dict(cfg, multi_include_adult=True)
        opened = gov.build_multi(enabled, subs_with_adult)
        self.assertEqual(len(opened["urls"]), 2)


class TestDecay(unittest.TestCase):
    def test_watch_and_out_then_recover(self):
        cfg = {"probe_fail_limit": 9, "decay_enabled": True,
               "decay_watch_after_days": 3, "decay_out_after_days": 7}
        h = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        api = "https://decay.example/api.php/vod/"
        fp = gov.api_fingerprint(api)
        # 过去 5 天不达标 + 今天 = 6 天 → watch
        ent = h["sites"].setdefault(fp, gov._new_entry())
        for i in range(5, 0, -1):
            ent["history"][gov._day(i)] = "not_pass"
        s = {"api": api, "_verdict": "uncertain"}
        st = gov.apply_history([s], h, cfg)
        self.assertEqual(s["_decay_watch"], True)
        self.assertFalse(s.get("_exclude"))
        self.assertEqual(st["watch"], 1)
        # 过去 6 天不达标 + 今天 = 7 天 → out
        h2 = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        ent2 = h2["sites"].setdefault(fp, gov._new_entry())
        for i in range(6, 0, -1):
            ent2["history"][gov._day(i)] = "not_pass"
        s2 = {"api": api, "_verdict": "uncertain"}
        st2 = gov.apply_history([s2], h2, cfg)
        self.assertTrue(s2["_exclude"])
        self.assertEqual(st2["out"], 1)
        h = h2
        # 任一日 alive → 立即回捞
        s3 = {"api": api, "_verdict": "alive"}
        st3 = gov.apply_history([s3], h, cfg)
        self.assertFalse(s3.get("_exclude"))
        self.assertEqual(st3["recovered"], 1)
        self.assertEqual(gov.not_pass_streak(h["sites"][fp]), 0)

    def test_decay_can_be_disabled(self):
        h = {"schema": gov.HISTORY_SCHEMA, "sites": {}}
        api = "https://off.example/api.php/vod/"
        fp = gov.api_fingerprint(api)
        h["sites"][fp] = dict(gov._new_entry(), history={gov._day(i): "not_pass" for i in range(10)})
        s = {"api": api, "_verdict": "uncertain"}
        gov.apply_history([s], h, {"probe_fail_limit": 9, "decay_enabled": False})
        self.assertFalse(s.get("_exclude"))


class TestQuality(unittest.TestCase):
    def test_detect_and_no_guess(self):
        self.assertEqual(gov.detect_quality("4K 2160P")[0], "4k")
        self.assertEqual(gov.detect_quality("蓝光1080P")[0], "1080p")
        self.assertEqual(gov.detect_quality("720p高清")[0], "720p")
        self.assertEqual(gov.detect_quality("普通视频"), ("", ""))
        self.assertEqual(gov.detect_quality("HD资源"), ("", ""), "泛指 HD 不算画质证据")
        self.assertEqual(gov.detect_quality("1920x1080")[0], "1080p")

    def test_quality_from_body(self):
        body = json.dumps({"list": [{"vod_name": "a", "vod_remarks": "1080P"}]})
        self.assertEqual(gov.quality_from_body(body)[0], "1080p")

    def test_quality_map_from_play_verify(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "tv_play_verify.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"results": [
                    {"api": "https://q.example/api.php/vod/", "verdict": "可播",
                     "resolution": "1920x1080", "quality": "1080p"},
                    {"api": "https://q.example/api.php/vod/", "verdict": "存疑", "quality": "4k"},
                ]}, f)
            m = gov.quality_map_from_play_verify(p)
            self.assertEqual(m[gov.canonical_api("https://q.example/api.php/vod/")], "1080p")

    def test_pools_skip_evidence_free_tier(self):
        s = {"name": "demo", "api": "https://q.example/api/"}
        sub = {"sites": [s]}
        out, idx = gov.build_quality_versions(
            {"quality_pools": ["4k", "1080p"], "quality_pool_min_sites": 1},
            sub, {id(s): {"tier": "1080p", "evidence": "1080P"}})
        self.assertEqual(idx["pools"]["4k"]["count"], 0)
        self.assertIn("证据不足", idx["pools"]["4k"]["reason"])
        self.assertEqual(idx["pools"]["1080p"]["count"], 1)
        self.assertTrue(any(p == "output/quality/subscribe_1080p.json" for p, _ in out))


class TestClientsAndMirrors(unittest.TestCase):
    def test_client_versions(self):
        sub = {"sites": [{"name": "cms", "api": "https://a.example/api/", "type": 1}],
               "_maintainer": {"site_count": 1}}
        full = {"sites": sub["sites"] + [
            {"name": "spider", "api": "csp_xxx", "type": 3,
             "jar": "https://j.example/a.jar;md5;aaaa"}]}
        out, idx = gov.build_client_versions(
            {"clients": ["tvbox", "fongmi"], "catvod_enabled": True,
             "client_output_dir": "output/clients"}, sub, full)
        paths = [p for p, _ in out]
        self.assertIn("output/clients/tvbox/video-recommended.json", paths)
        self.assertTrue(any("/catvod/catvod-" in p for p in paths))
        self.assertEqual(idx["catvod"]["sites"], 1)

    def test_mirror_probe_offline(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class H(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                b = b"ok" if self.path.startswith("/good") else b"bad"
                self.send_response(200 if self.path.startswith("/good") else 404)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = "http://127.0.0.1:%d/" % srv.server_address[1]
            idx = {"items": [{"name": "x", "path": "output/x.json", "candidates": [
                {"channel": "raw", "url": base + "good"},
                {"channel": "gitee", "url": base + "bad"},
                {"channel": "jsdelivr", "url": base + "skip"},
            ]}]}
            st = gov.probe_mirrors({"mirror_probe": True, "mirror_probe_timeout": 2,
                                    "mirror_probe_channels": ["raw", "gitee"],
                                    "mirror_probe_max": 10}, idx)
            self.assertEqual(st["checked"], 2)
            self.assertEqual(st["reachable"], 1)
            self.assertEqual(st["failed"], 1)
            self.assertTrue(idx["items"][0]["verified"])
            self.assertEqual(idx["items"][0]["best_channel"], "raw")
            # 未列入通道的候选不应被误判
            self.assertNotIn("reachable", idx["items"][0]["candidates"][2])
            st2 = gov.probe_mirrors({"mirror_probe": False}, idx)
            self.assertFalse(st2["enabled"])
        finally:
            srv.shutdown()
            srv.server_close()


class TestPlayVerify(unittest.TestCase):
    def test_aes_and_resolution_across_levels(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import tv_play_verify as pv

        class H(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                routes = {
                    "/master.m3u8": b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k.bin"\n'
                                    b'#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080\n'
                                    b'/level.m3u8\n',
                    "/level.m3u8": b'#EXTM3U\n/seg.ts\n',
                    "/seg.ts": b"\x47\x00\x01\x02" + b"x" * 200,
                }
                b = routes.get(self.path, b"")
                self.send_response(200 if b else 404)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            rec = pv.verify_one("demo", base + "/master.m3u8", "https://api.example/vod/")
            self.assertEqual(rec["verdict"], "可播")
            self.assertEqual(rec["quality"], "1080p")
            self.assertEqual(rec["resolution"], "1920x1080")
            self.assertTrue(rec["aes_key"], "一级 m3u8 声明的 AES-128 不能丢")
            self.assertEqual(rec["api"], "https://api.example/vod/")
        finally:
            srv.shutdown()
            srv.server_close()


class TestJarLoadFailure(unittest.TestCase):
    """jar 加载失败治理：顶层 spider 清空、站点级 spider 剥离、假站剔除、csp_ key 改写。"""

    def test_global_spider_cleared(self):
        base = app.build_base_config(
            [{"config": {"spider": "./ztha.jar;md5;fa149671d3bfb3a718b98c77f47cef45",
                         "sites": [], "lives": []}}],
            {"clear_global_spider": True})
        self.assertEqual(base["spider"], "", "顶层相对路径 jar 必须清空，否则影视仓报 jar加载失败")

    def test_global_spider_kept_when_disabled(self):
        base = app.build_base_config([{"config": {"spider": "./ztha.jar", "sites": []}}],
                                     {"clear_global_spider": False})
        self.assertEqual(base["spider"], "./ztha.jar")

    def test_strip_relative_spider_on_cms_site(self):
        s = {"key": "非凡", "name": "非凡", "type": 1,
             "api": "http://ffzy1.tv/api.php/provide/vod/",
             "spider": "./fty.jar;md5;3d161697458ecbcd2651a749db761ba1"}
        kept, st = app._prepare_sites_for_output([s], {"strip_site_spider": True})
        self.assertNotIn("spider", kept[0], "type=1 采集站不需要 jar，相对路径必然 404")
        self.assertEqual(st["spider_stripped"], 1)
        self.assertEqual(st["spider_relative"], 1)

    def test_strip_http_spider_on_cms_site(self):
        s = {"key": "天堂", "name": "天堂", "type": 1,
             "api": "http://caiji.dyttzyapi.com/api.php/provide/vod/",
             "spider": "https://szyyds.cn/tv/x.jpg;md5;4ce29ce2"}
        kept, st = app._prepare_sites_for_output([s], {"strip_site_spider": True})
        self.assertNotIn("spider", kept[0])
        self.assertEqual(st["spider_stripped"], 1)
        self.assertEqual(st["spider_relative"], 0, "http spider 不算相对路径")

    def test_keep_spider_on_real_crawler(self):
        s = {"key": "csp_Wogg", "name": "Wogg", "type": 3, "api": "csp_Wogg",
             "spider": "./spider.jar;md5;abc"}
        kept, st = app._prepare_sites_for_output(
            [s], {"strip_site_spider": True, "host_relative_jars": False})
        self.assertEqual(kept[0]["spider"], "./spider.jar;md5;abc", "真爬虫源必须保留 spider")
        self.assertEqual(kept[0]["key"], "csp_Wogg", "真爬虫源 key 前缀不能改")
        self.assertEqual(st["spider_stripped"], 0)

    def test_strip_disabled_keeps_spider(self):
        s = {"key": "a", "name": "a", "type": 1, "api": "http://x/api.php", "spider": "./a.jar"}
        kept, _ = app._prepare_sites_for_output([s], {"strip_site_spider": False})
        self.assertEqual(kept[0]["spider"], "./a.jar")

    def test_drop_fake_site(self):
        sites = [
            {"key": "公告", "name": "更新公告", "type": 1,
             "api": "https://7952.kstore.vip/JAR/lib/genxin.json"},
            {"key": "正常", "name": "正常站", "type": 1,
             "api": "http://x.com/api.php/provide/vod/"},
        ]
        kept, st = app._prepare_sites_for_output(sites, {"drop_fake_sites": True})
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["key"], "正常")
        self.assertEqual(st["fake_dropped"], 1)
        self.assertIn("更新公告", st["fake_sites"])

    def test_fake_site_disabled_keeps(self):
        sites = [{"key": "公告", "name": "更新公告", "type": 1,
                  "api": "https://x/genxin.json"}]
        kept, _ = app._prepare_sites_for_output(sites, {"drop_fake_sites": False})
        self.assertEqual(len(kept), 1)

    def test_csp_key_prefix_renamed(self):
        sites = [
            {"key": "csp_非凡资源", "name": "非凡", "type": 1,
             "api": "http://ffzy1.tv/api.php/provide/vod/"},
            {"key": "csp_xml_光速", "name": "光速", "type": 1,
             "api": "https://api.guangsuapi.com/api.php/provide/vod/"},
        ]
        kept, st = app._prepare_sites_for_output(sites, {"strip_csp_key_prefix": True})
        self.assertEqual(kept[0]["key"], "非凡资源")
        self.assertEqual(kept[1]["key"], "光速")
        self.assertEqual(st["csp_key_renamed"], 2)

    def test_csp_key_no_collision(self):
        sites = [
            {"key": "csp_光速", "name": "a", "type": 1, "api": "http://x1/api.php"},
            {"key": "csp_xml_光速", "name": "b", "type": 1, "api": "http://x2/api.php"},
        ]
        kept, _ = app._prepare_sites_for_output(sites, {"strip_csp_key_prefix": True})
        self.assertNotEqual(kept[0]["key"], kept[1]["key"], "改写后 key 必须仍唯一")

    def test_csp_key_kept_when_disabled(self):
        sites = [{"key": "csp_非凡资源", "name": "非凡", "type": 1,
                  "api": "http://ffzy1.tv/api.php/provide/vod/"}]
        kept, _ = app._prepare_sites_for_output(sites, {"strip_csp_key_prefix": False})
        self.assertEqual(kept[0]["key"], "csp_非凡资源")

    def test_duplicate_keys_deduped(self):
        """上游源本身有同名不同 api 的重复 key，TVBox 会让后者静默覆盖前者。"""
        sites = [
            {"key": "非凡", "name": "影视|非凡[直连]", "type": 1,
             "api": "http://ffzy.tv/api.php/provide/vod/"},
            {"key": "非凡", "name": "非凡┃影视", "type": 1,
             "api": "http://cj.ffzyapi.com/api.php/provide/vod"},
        ]
        kept, st = app._prepare_sites_for_output(sites, {"dedup_site_keys": True})
        keys = [s["key"] for s in kept]
        self.assertEqual(len(keys), len(set(keys)), "输出 key 必须唯一")
        self.assertEqual(kept[0]["key"], "非凡")
        self.assertEqual(kept[1]["key"], "非凡_1")
        self.assertEqual(st["key_deduped"], 1)

    def test_dedup_disabled_keeps_duplicates(self):
        sites = [{"key": "a", "name": "a", "type": 1, "api": "http://x1/api.php"},
                 {"key": "a", "name": "b", "type": 1, "api": "http://x2/api.php"}]
        kept, st = app._prepare_sites_for_output(sites, {"dedup_site_keys": False})
        self.assertEqual(kept[0]["key"], kept[1]["key"])
        self.assertEqual(st["key_deduped"], 0)

    def test_combined_real_world_shape(self):
        """复现线上真实形态：51/59 站带 spider、14 个相对路径、1 个假站、6 个 csp_ key。"""
        sites = [
            {"key": "csp_非凡资源", "name": "非凡", "type": 1,
             "api": "http://ffzy1.tv/api.php/provide/vod/",
             "spider": "./fty.jar;md5;3d161697458ecbcd2651a749db761ba1"},
            {"key": "天堂", "name": "天堂", "type": 1,
             "api": "http://caiji.dyttzyapi.com/api.php/provide/vod/",
             "spider": "https://szyyds.cn/tv/x.jpg;md5;4ce29ce2"},
            {"key": "裤佬体育", "name": "更新公告", "type": 1,
             "api": "https://7952.kstore.vip/JAR/lib/genxin.json"},
        ]
        kept, st = app._prepare_sites_for_output(sites, {})
        self.assertEqual(len(kept), 2, "假站必须剔除")
        self.assertEqual(st["spider_stripped"], 2)
        self.assertEqual(st["spider_relative"], 1)
        self.assertEqual(st["fake_dropped"], 1)
        for s in kept:
            self.assertNotIn("spider", s)
            self.assertFalse(str(s.get("key", "")).lower().startswith("csp_"))


class TestJarHosting(unittest.TestCase):
    """本仓托管 jar：相对 jar 改写为绝对 URL、md5 以实测为准、缺类站剔除。"""

    MANIFEST = {
        "./spider.jar": {"md5": "aaa111", "size": 10, "classes": {"Good", "AlsoGood"}},
        "./jar/pg.jar": {"md5": "bbb222", "size": 20, "classes": {"AliShare"}},
    }
    CFG = {"host_relative_jars": True, "jar_pin_md5": True,
           "drop_sites_missing_class": True,
           "jar_base_url": "https://example.com/output/"}

    def test_relative_jar_rewritten_to_absolute(self):
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "spider": "./spider.jar"}
        st, _ = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "ok")
        self.assertEqual(
            s["spider"],
            "https://example.com/output/spider.jar;md5;aaa111")

    def test_declared_md5_replaced_by_measured(self):
        """上游声明的 md5 与实际文件不符时，必须以本仓实测 md5 为准。"""
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_AliShare",
             "spider": "./jar/pg.jar;md5;deadbeefdeadbeefdeadbeefdeadbeef"}
        st, _ = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "ok")
        self.assertIn(";md5;bbb222", s["spider"])
        self.assertNotIn("deadbeef", s["spider"])

    def test_query_style_md5_also_handled(self):
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "spider": "./spider.jar?md5=oldoldold"}
        st, _ = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "ok")
        self.assertEqual(s["spider"],
                         "https://example.com/output/spider.jar;md5;aaa111")

    def test_missing_class_reported(self):
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_NotThere",
             "spider": "./spider.jar"}
        st, detail = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "missing_class")
        self.assertIn("NotThere", detail)
        self.assertEqual(s["spider"], "./spider.jar", "缺类站不应被改写")

    def test_unhosted_jar_reported(self):
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_X",
             "spider": "./pro.jar"}
        st, _ = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "unhosted")

    def test_external_jar_untouched(self):
        """走外部绝对 URL 的 jar 保持原样（已验证可达）。"""
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "jar": "https://www.cttv.vip/ys/jar/ctyl.jar"}
        st, _ = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "skipped")
        self.assertEqual(s["jar"], "https://www.cttv.vip/ys/jar/ctyl.jar")

    def test_external_jar_clears_leftover_relative_spider(self):
        """外部 jar 生效时，同站残留的相对 spider 仍会 404，必须清掉。"""
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "jar": "https://cdn.example.com/x.jpg;md5;abc",
             "spider": "./spider.jar"}
        st, _ = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "skipped")
        self.assertNotIn("spider", s)
        self.assertEqual(s["jar"], "https://cdn.example.com/x.jpg;md5;abc")

    def test_external_jar_keeps_absolute_spider(self):
        """外部 jar 站的绝对 spider 不动。"""
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "jar": "https://cdn.example.com/x.jar",
             "spider": "https://cdn.example.com/y.jar"}
        app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(s["spider"], "https://cdn.example.com/y.jar")

    def test_jar_field_precedence_and_sync(self):
        """jar 字段优先；同时存在相对 spider 时一并同步，避免两处指向不一致。"""
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "jar": "./spider.jar", "spider": "./spider.jar"}
        st, _ = app._host_site_jar(s, self.CFG, self.MANIFEST)
        self.assertEqual(st, "ok")
        self.assertEqual(s["jar"], s["spider"])
        self.assertTrue(s["jar"].startswith("https://example.com/output/"))

    def test_csp_xml_prefix_class_lookup(self):
        man = {"./x.jar": {"md5": "m", "size": 1, "classes": {"Foo"}}}
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_xml_Foo",
             "spider": "./x.jar"}
        st, _ = app._host_site_jar(s, self.CFG, man)
        self.assertEqual(st, "ok")

    def test_disabled_keeps_original(self):
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "spider": "./spider.jar"}
        st, _ = app._host_site_jar(s, {"host_relative_jars": False}, self.MANIFEST)
        self.assertEqual(st, "skipped")
        self.assertEqual(s["spider"], "./spider.jar")

    def test_prepare_drops_missing_class_site(self):
        manifest = {"jars": {"./spider.jar": {
            "md5": "aaa111", "size": 10, "classes": "Good AlsoGood"}}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            json.dump(manifest, f)
            mpath = f.name
        try:
            cfg = dict(self.CFG, jar_manifest=mpath)
            sites = [
                {"key": "a", "name": "好站", "type": 3, "api": "csp_Good",
                 "spider": "./spider.jar"},
                {"key": "b", "name": "废站", "type": 3, "api": "csp_NotThere",
                 "spider": "./spider.jar"},
                {"key": "c", "name": "采集站", "type": 1,
                 "api": "http://x.com/api.php/provide/vod/"},
            ]
            kept, st = app._prepare_sites_for_output(sites, cfg)
        finally:
            os.unlink(mpath)
        names = [s["name"] for s in kept]
        self.assertIn("好站", names)
        self.assertNotIn("废站", names)
        self.assertEqual(st["jar_hosted"], 1)
        self.assertEqual(st["jar_dropped"], 1)
        self.assertEqual(len(st["class_missing"]), 1)

    def test_external_jar_md5_fixed(self):
        """外部 jar 声明 md5 过期时按实测修正表改写，避免客户端拒载。"""
        cfg = dict(self.CFG, external_jar_md5_fixes={"oldmd5": "newmd5"})
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "jar": "https://cdn.example.com/dongli.jar;md5;oldmd5"}
        st, _ = app._host_site_jar(s, cfg, self.MANIFEST)
        self.assertEqual(st, "skipped")
        self.assertEqual(s["jar"], "https://cdn.example.com/dongli.jar;md5;newmd5")

    def test_external_jar_unmapped_md5_untouched(self):
        """不在修正表里的外部 jar md5 保持原样。"""
        cfg = dict(self.CFG, external_jar_md5_fixes={"oldmd5": "newmd5"})
        s = {"key": "k", "name": "n", "type": 3, "api": "csp_Good",
             "jar": "https://cdn.example.com/x.jar;md5;other"}
        app._host_site_jar(s, cfg, self.MANIFEST)
        self.assertEqual(s["jar"], "https://cdn.example.com/x.jar;md5;other")

    def test_prepare_drops_csp_without_jar(self):
        """csp_ 站无任何 jar/spider 引用时必然加载失败，应剔除。"""
        cfg = dict(self.CFG, drop_csp_without_jar=True,
                   drop_csp_api_classes=[], host_relative_jars=False)
        sites = [
            {"key": "a", "name": "无jar", "type": 3, "api": "csp_PanTaFishGuard"},
            {"key": "b", "name": "有外部jar", "type": 3, "api": "csp_AiWan",
             "jar": "https://cdn.example.com/d.jar;md5;abc"},
            {"key": "c", "name": "js站", "type": 3,
             "api": "https://cdn.example.com/x.js"},
        ]
        kept, st = app._prepare_sites_for_output(sites, cfg)
        names = [s["name"] for s in kept]
        self.assertNotIn("无jar", names)
        self.assertIn("有外部jar", names)
        self.assertIn("js站", names, "js 站不依赖 jar，不能被误删")
        self.assertEqual(st["csp_drop"], 1)

    def test_prepare_drops_blacklisted_csp_class(self):
        """类名黑名单剔除外部 jar 已 404 的站，但不能误伤其他 csp_ 站。"""
        cfg = dict(self.CFG, drop_csp_api_classes=["Movie2"],
                   drop_csp_without_jar=True, host_relative_jars=False)
        sites = [
            {"key": "a", "name": "咕噜", "type": 3, "api": "csp_Movie2",
             "jar": "http://www.wya6.cn/tz/wyog.php"},
            {"key": "b", "name": "正常", "type": 3, "api": "csp_AiWan",
             "jar": "https://cdn.example.com/d.jar;md5;abc"},
        ]
        kept, st = app._prepare_sites_for_output(sites, cfg)
        self.assertEqual([s["name"] for s in kept], ["正常"])
        self.assertEqual(st["csp_drop"], 1)
        self.assertIn("Movie2", st["csp_dropped"][0])

    def test_prepare_external_md5_fixed_counted(self):
        """外部 jar md5 修正要能在统计里体现，便于运行时核对。"""
        cfg = dict(self.CFG, host_relative_jars=True,
                   external_jar_md5_fixes={"oldmd5": "newmd5"},
                   drop_csp_without_jar=True, drop_csp_api_classes=[])
        sites = [{"key": "a", "name": "修md5", "type": 3, "api": "csp_Good",
                  "jar": "https://cdn.example.com/x.jar;md5;oldmd5"}]
        kept, st = app._prepare_sites_for_output(sites, cfg)
        self.assertEqual(len(kept), 1)
        self.assertIn(";md5;newmd5", kept[0]["jar"])
        self.assertEqual(st["external_md5_fixed"], 1)

    def test_real_manifest_loads(self):
        """仓库自带的 jar_manifest.json 必须可解析且每个 jar 有 md5 与类。"""
        if not os.path.exists("jar_manifest.json"):
            self.skipTest("jar_manifest.json 不存在")
        man = app.load_jar_manifest({"jar_manifest": "jar_manifest.json"})
        self.assertGreater(len(man), 0)
        for rel, info in man.items():
            self.assertTrue(rel.startswith("./"), rel)
            self.assertTrue(info["md5"], rel)
            self.assertGreater(len(info["classes"]), 0, rel)


if __name__ == "__main__":
    unittest.main()
