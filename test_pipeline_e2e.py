#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端离线流水线验证：本地 HTTP 服务模拟 CMS 源，跑两轮 main.py。

轮 1：3 个站点 -> 生成主/全量/多仓/徽章/镜像/失败记忆。
轮 2：源缩水到 1 个站点 -> 回归熔断，订阅文件逐字节不变，
      但影视仓多仓索引仍由流水线生成（内容恒定，不受熔断拦截）。

运行：python -m unittest -v test_pipeline_e2e
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE = {"sites": 3, "port": 0}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/cfg.json":
            n = STATE["sites"]
            doc = {
                "spider": "", "parses": [], "lives": [],
                "sites": [{"key": "s%d" % i, "name": "site%d" % i, "type": 1,
                           "api": "http://127.0.0.1:%d/api%d/" % (STATE["port"], i)}
                          for i in range(n)],
            }
            body = json.dumps(doc).encode("utf-8")
            code = 200
        elif path.startswith("/api"):
            body = json.dumps({"code": 1, "list": [
                {"vod_id": "1", "vod_name": "demo", "vod_play_url": "http://x/y.m3u8",
                 "vod_remarks": "1080P"}
            ]}).encode("utf-8")
            code = 200
        else:
            body, code = b"not found", 404
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        STATE["port"] = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_two_rounds(self):
        with tempfile.TemporaryDirectory() as d:
            src = "http://127.0.0.1:%d/cfg.json" % STATE["port"]
            cfg = {
                "sources": [src], "sources_file": "",
                "manual_file": os.path.join(d, "none.txt"),
                "keyword": "电影",
                "timeout": 3, "workers": 4, "retries": 0,
                "probe_keywords": [], "probe_keyword_limit": 1,
                "home_list_check": True, "content_check": True,
                "content_strict": True, "allow_empty_result": False,
                "adult_mode": "exclude", "filter_adult": True,
                "min_sites": 1, "main_top_n": 60, "main_min_probe_kind": "vod",
                "main_max_latency_ms": 0, "speed_report": False,
                "probe_history": os.path.join(d, "probe_history.json"),
                "status": os.path.join(d, "status.md"),
                "status_json": os.path.join(d, "status.json"),
                "output": os.path.join(d, "subscribe.json"),
                "all_output": os.path.join(d, "subscribe_all.json"),
                "adult_output": os.path.join(d, "subscribe_adult.json"),
                "multi_output": os.path.join(d, "subscribe_multi.json"),
                "badge_output": os.path.join(d, "shield.json"),
                "mirrors_output": os.path.join(d, "mirrors.json"),
                "mirror_probe": False,  # 离线测试不访问公网镜像
                "quality_pools": ["4k", "1080p", "720p", "sd"],
                "quality_output_dir": os.path.join(d, "quality"),
                "clients": ["tvbox", "fongmi"],
                "client_output_dir": os.path.join(d, "clients"),
                "repo": "pettryi/tvbox-subscribe",
                "yingcang_multi_enabled": True,
                "yingcang_multi_output": os.path.join(d, "subscribe_yingcang.json"),
                "guard_enabled": True,
            }
            cfg_path = os.path.join(d, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False)

            STATE["sites"] = 3
            r1 = subprocess.run([sys.executable, "main.py", "-c", cfg_path],
                                cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(r1.returncode, 0, r1.stdout[-1500:] + r1.stderr[-1500:])
            with open(cfg["output"], encoding="utf-8") as f:
                sub1 = f.read()
            d1 = json.loads(sub1)
            self.assertEqual(len(d1["sites"]), 3)
            self.assertTrue(os.path.exists(cfg["multi_output"]))
            self.assertTrue(os.path.exists(cfg["badge_output"]))
            self.assertTrue(os.path.exists(cfg["mirrors_output"]))
            with open(cfg["status_json"], encoding="utf-8") as f:
                st1 = json.load(f)
            self.assertFalse(st1["guard"]["aborted"])
            self.assertEqual(st1["totals"]["alive"], 3)
            self.assertTrue(os.path.exists(cfg["probe_history"]))
            with open(cfg["multi_output"], encoding="utf-8") as f:
                multi = json.load(f)
            self.assertTrue(any("tvbox-subscribe/main/output/subscribe.json" in u["url"] for u in multi["urls"]))
            self.assertTrue(os.path.exists(os.path.join(d, "quality/index.json")))
            self.assertTrue(os.path.exists(os.path.join(d, "clients/index.json")))
            with open(os.path.join(d, "quality/index.json"), encoding="utf-8") as f:
                qi = json.load(f)
            self.assertEqual(qi["pools"]["4k"]["count"], 0, "无证据不应建 4K 池")
            self.assertEqual(qi["pools"]["1080p"]["count"], 3, "应端到端建出 1080P 池")
            self.assertTrue(os.path.exists(os.path.join(d, "quality/subscribe_1080p.json")))
            with open(cfg["mirrors_output"], encoding="utf-8") as f:
                mirrors = json.load(f)
            self.assertFalse(mirrors["verified"])
            self.assertFalse(mirrors["probe"]["enabled"])
            # 第一轮：影视仓多仓照常生成
            yc_path = cfg["yingcang_multi_output"]
            self.assertTrue(os.path.exists(yc_path), "第一轮应生成影视仓多仓")
            with open(yc_path, encoding="utf-8") as f:
                yc1 = json.load(f)
            self.assertGreater(len(yc1["urls"]), 0)

            STATE["sites"] = 1
            # 删掉多仓文件，验证熔断轮是否真的重新生成（而不是残留旧文件）
            os.remove(yc_path)
            r2 = subprocess.run([sys.executable, "main.py", "-c", cfg_path],
                                cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(r2.returncode, 0, r2.stdout[-1500:] + r2.stderr[-1500:])
            with open(cfg["output"], encoding="utf-8") as f:
                sub2 = f.read()
            self.assertEqual(sub1, sub2, "熔断后订阅文件不应被覆盖")
            with open(cfg["status_json"], encoding="utf-8") as f:
                st2 = json.load(f)
            self.assertTrue(st2["guard"]["aborted"], st2["guard"])
            self.assertTrue(any("主订阅" in r for r in st2["guard"]["reasons"]))
            # 第二轮：熔断触发，但影视仓多仓必须仍被生成（内容恒定，与轮1一致）
            self.assertTrue(os.path.exists(yc_path),
                            "回归熔断不应阻断影视仓多仓索引生成")
            with open(yc_path, encoding="utf-8") as f:
                yc2 = json.load(f)
            self.assertEqual(yc1, yc2, "多仓索引内容恒定，熔断前后应一致")


if __name__ == "__main__":
    unittest.main()
