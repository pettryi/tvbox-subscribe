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


if __name__ == "__main__":
    unittest.main()
