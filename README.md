# 影视源自动维护 · GitHub Actions 版

用 GitHub 免费的定时任务，每天自动抓取影视源、测活、去重，并生成订阅供影视仓（TVBox）使用。

## 为什么用 GitHub 版

之前 Gitee Go 一直「空跑」（显示成功但阶段不执行），GitHub Actions 更成熟稳定，且同样免费。核心设计：

- **真实源不进仓库**：通过 Secrets 存放 Base64，运行时才注入
- **成人内容单独留存**：成人订阅和报告作为运行产物（artifact），不提交到公开仓库
- **空订阅保护**：万一抓不到任何源，不会把正常订阅覆盖成 0 站

> ⚠️ **国内访问提醒**：GitHub 的 raw 链接在国内有时不稳定。如果影视仓拉取失败，可把订阅文件通过之前的方式同步到 Gitee（那份方案已验证可用）。定时任务用 GitHub 跑，订阅文件用 Gitee 分发，两者可以组合。

---

## 一、准备真实源的 Base64

真实源**不要**明文写进仓库，要先转成 Base64。

我已经帮你生成好了，就在这个文件夹里的 **`真实源BASE64-填Secrets用.txt`**（2084 字符），打开全选复制即可。

> 🔒 **这个文件已在 `.gitignore` 里排除，绝对不要手动上传到 GitHub 仓库**——它解码后就是全部真实源地址（含成人站点）。它只用于填到 GitHub Secrets 里，填完就没用了。

需要自己重新生成时，在存有真实源的目录（`影视源工具-本地版`）打开 PowerShell 执行：

```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("sources.txt"))
```

如果你之前填过 Gitee 的 `SOURCES_B64`，那串和这里的是一样的，直接复用也行。

---

## 二、新建 GitHub 仓库

1. 打开 <https://github.com> 登录，点右上角 `+` → `New repository`
2. 填写：
   - **Repository name**：例如 `tvbox-subscribe`（随便起，记住它）
   - **Description**：可留空
   - **选 Public（公开）** ← 重要！私有仓库的 raw 链接影视仓访问不了
   - **不要**勾选 "Add a README file" / ".gitignore" / "license"（保持空仓库）
3. 点 `Create repository`

记下两个信息：
- 用户名：例如 `pettry`
- 仓库名：例如 `tvbox-subscribe`

---

## 三、上传本文件夹的内容到仓库

在本文件夹（`影视源工具-GitHub版`）打开 PowerShell（右键菜单已配置「在此处打开 PowerShell」），依次执行：

```powershell
git init
git add .
git commit -m "init"
git branch -M main
git remote add origin https://github.com/你的用户名/你的仓库名.git
git push -u origin main
```

把 `你的用户名/你的仓库名` 换成实际的，例如 `pettry/tvbox-subscribe`。

> 如果提示要登录：GitHub 现在用 **Personal Access Token** 当密码（不是账号密码）。没有的话去 Settings → Developer settings → Personal access tokens 生成一个，勾 `repo` 权限。
>
> 如果完全不想用命令行，也可以在 GitHub 网页仓库点 `uploading an existing file`，把本文件夹里**除 `.git` 外的所有文件**（含隐藏的 `.github` 文件夹）拖进去提交。

---

## 四、配置 Secrets（关键步骤）

在 GitHub 仓库页面：**Settings** → 左侧 **Secrets and variables** → **Actions** → **New repository secret**

添加这一条：

| Name | Value |
|---|---|
| `SOURCES_B64` | 第一步生成的那一长串 Base64 |

（如果有手工源，再加一条 `MANUAL_SOURCES_B64`；没有就不用加。）

> Secrets 的值在 GitHub 上会显示为加密的圆点，任何人（包括你）都无法再次查看，只能重新覆盖。填完保存即可。

---

## 五、启用 Actions 并运行

1. 点仓库顶部的 **Actions** 标签。首次进入会提示启用 workflows，点 `I understand, enable workflows`
2. 左侧选 `订阅源自动维护`，右侧点 **Run workflow** → 选 `main` 分支 → 点绿色 `Run workflow` 按钮
3. 等 2～5 分钟（20 个源展开测活需要几分钟），点进这次运行看实时日志

日志里出现这些就说明对了：

```
SOURCES_B64 长度: 2084
sources.txt 行数: 45
主订阅站点数: 84
```

---

## 六、影视仓订阅地址

运行成功后，会生成**两份订阅**，按需选用（站点太多会让 TVBox/影视仓打开卡顿，所以默认推荐主订阅）：

| 订阅 | 说明 | 地址（pettry 仓库示例） |
| --- | --- | --- |
| **主订阅（推荐）** | 按本次测活结果筛选：影视仓可见的真视频优先，剔除响应超过 `main_max_latency_ms`(默认 3000ms) 的站，再取最快的 **60 个**（`main_top_n` 可改）；打开流畅不卡死 | `https://raw.githubusercontent.com/pettryi/tvbox-subscribe/main/output/subscribe.json` |
| **全量订阅** | 全部通过测活的站点，同样按速度排序，站点多、内容丰富但加载较慢 | `https://raw.githubusercontent.com/pettryi/tvbox-subscribe/main/output/subscribe_all.json` |
| **成人订阅** | 独立仓库，仅 `subscribe.json`，站点名已脱敏为 `1BJ` | `https://raw.githubusercontent.com/pettryi/tvbox-subscribe-adult/main/subscribe.json` |

把想要的那个链接填进影视仓的「配置地址」即可。

**速度排序与筛选规则**：每天定时对所有站点重新测活并记录响应耗时，按「拿到真实视频 → 空结果 → 爬虫源未测内容」分层、同层按耗时从小到大排序。主订阅只取 `main_min_probe_kind=vod`（真正拿到视频）且耗时不超过 `main_max_latency_ms` 的站，最多 60 个；若过滤后一个站都没有，会自动回退到全部存活站，避免订阅被清空。完整排行和耗时分位数见每次运行提交的 `output/status.json` 与 Summary 报告。

> 想订阅全部站点就用全量订阅；日常流畅使用用主订阅。两份地址由同一份数据每天自动更新。

---

## 七、定时与手动运行

- **自动运行**：默认每天北京时间 08:00（配置里 cron `0 0 * * *` 是 UTC 时间）
  - 想改时间：编辑 `.github/workflows/subscribe.yml` 里的 `cron`，注意换算成 UTC（北京时间减 8 小时）
  - GitHub 定时任务在高峰期可能延迟几十分钟，属正常现象
- **手动运行**：随时按第五步点 `Run workflow`

---

## 八、常见问题

| 现象 | 原因 / 解决 |
|---|---|
| 日志显示 `SOURCES_B64 长度: 0` | Secret 没配或名字拼错，回第四步检查 |
| 提示 `base64: invalid input` | Base64 复制时多了空格或换行，重新生成一整串 |
| 主订阅站点数是 0 | 源暂时不可访问，保护机制会阻止提交，不会覆盖正常订阅 |
| push 被拒绝（403 / protected branch） | 仓库 Settings → Branches 里给 `main` 加了保护，取消或允许 bot 推送 |
| raw 链接 404 | 确认仓库是 Public、分支是 `main`、文件已成功提交 |
| 国内 raw 链接打不开 | GitHub 网络问题，把订阅文件同步到 Gitee 分发（组合方案） |

---

## 内容校验（防"假存活"）

测活不只是看"能不能返回页面"，还会**校验返回内容到底是不是视频源数据**，避免把错误页、验证码页、空壳响应误当成有效源。

判定规则：

| 返回内容 | 判定 |
|---|---|
| JSON 有 `list` 且条目含 `vod_id`/`vod_name` 等视频字段 | 有效视频源 |
| XML 含 `<rss>` + `<video>` + `recordcount` | 有效视频源 |
| 标准 CMS 空结果（`list:[]` + `code:1`/`recordcount:0`，源正常只是没搜到） | 有效（空结果） |
| `403`/验证码/登录墙/`code:-1`/纯 HTML 首页/无视频字段的空壳 | 失效 |

相关开关在 `config.json`（按需调整）：

| 开关 | 默认 | 说明 |
|---|---|---|
| `content_check` | `true` | 总开关。设为 `false` 回退到旧的"只看能否返回"逻辑 |
| `content_strict` | `true` | 严格模式。设为 `true` 时连"标准空结果"也判失效 |
| `allow_empty_result` | `false` | 是否把"标准 CMS 空结果"算作有效源；当前只保留真视频站 |
| `invalid_keywords` | 见配置 | 命中即判失效的页面特征词（错误页/验证码等），可自行增删 |
| `keyword` / `probe_keywords` | `电影` / `动作,国产,综艺` | 搜索兜底关键词，按顺序尝试；不再用无意义的 `test` 占位 |
| `main_min_probe_kind` | `vod` | 主订阅只收真正拿到视频的站；留空则允许空结果/爬虫站进主订阅 |
| `main_max_latency_ms` | `3000` | 主订阅剔除响应超过该耗时的站；设为 `0` 关闭 |

> 说明：影视仓首页可见性由 `home_list_check` 用列表接口单独验证，搜索只是兜底。测活摘要（总数、耗时 p50/p90、主订阅各层数量、入选排行）会提交到 `output/status.json`，下次调参直接看这份数据即可。

---

## 可靠性治理（2026-12-10 迭代，借鉴 ym-tvbox / hebijunge / Lightconer）

- **三态探活**：`alive` / `dead` / `uncertain`。403/429/5xx/超时/TLS 失败算「不确定」，保留进全量但不进主订阅；只有 404/410、永久 DNS 失败、确认非视频内容才是 `dead` 候选。dead 需**同轮二次确认 + 连续 2 次**（`probe_fail_limit`）才剔除，同一天只计一次。
- **失败记忆不泄露源地址**：`output/probe_history.json` 只存站点 URL 规范键的 SHA-256 指纹前 16 位和计数，不存明文地址；通过则清零。
- **回归熔断**：本轮主订阅/全量站点数低于 3，或较上一版缩水超过 20%（`guard_regression_ratio`），不写订阅产物（主/全量/电视版等），保留上一版；状态文件照常更新，`status.json.guard` 写明原因。**唯一例外**：影视仓多仓索引内容恒定、不依赖本轮测活，熔断时也照常生成并提交，避免用户填写的多仓地址缺文件；Actions 熔断时只提交状态与多仓索引，其余产物保持上一版。
- **原子写**：所有产物同目录 `.tmp` → fsync → 回读校验 → `os.replace`；校验失败旧文件保持不变。
- **URL 规范键**：剥 GitHub 代理前缀、host 小写去 www/默认端口、剥 `ac/pg/wd` 等探活参数，**path 大小写保留**（避免把两个不同接口误合并）。
- **TLS**：默认严格校验证书；仅对该 host 显式降级一次并写进报告（`tls_verify` / `tls_insecure_fallback`），不再静默忽略全部证书错误。
- **脚本依赖治理**：预收集 `jar;md5;hex` 针脚，同一 URL 针脚冲突统一为首次值，无 pin 继承已知 pin；`http://` 且无 pin 的 jar 可开关剔除（默认关，避免一次性误伤）。不下载、不执行 jar/js。
- **影视仓专用多仓**（`output/subscribe_yingcang.json`）：影视仓/标准 TVBox 直接填这一个地址即可切换仓。纯 `{"urls":[{"name","url"}]}` 格式，只列 3 个标准单仓（电视纯净版→主订阅Top60→全量订阅），按稳定性排序、影视仓取第一个成功加载的仓；**不含成人仓/画质空池/客户端重复副本/猫影视 jar 分组**，子节点全是单仓、不套娃。开关 `yingcang_multi_enabled`。订阅地址：
  `https://raw.githubusercontent.com/pettryi/tvbox-subscribe/main/output/subscribe_yingcang.json`
- **通用多仓/状态产物**：`output/subscribe_multi.json`（主/全量/电视版/画质池/客户端索引，信息全但与影视仓格式有差异，影视仓请用上面的专用文件；**默认不含成人订阅**——成人件只同步独立仓，公开仓没有该文件，列进去必然 404，可用 `multi_include_adult=true` 打开）、`output/shield.json`（徽章数据）、`output/mirrors.json`（raw/ghproxy/jsDelivr/Gitee 候选 + `probe` 实测结果；jsDelivr 地址格式为 `gh/<owner>/<repo>@<branch>/<path>`，缺仓库名会 400）。
- **7 天衰减**（借鉴 hebijunge `validated_state.py`）：`probe_history.json` 同时记每日 `history`（alive=pass，其余=not_pass）。连续 3 日（`decay_watch_after_days`）不达标 → `watch`，默认不进主订阅；连续 7 日（`decay_out_after_days`）→ `out`，全量也剔除；任一日 alive 立即复位回捞。与连续失败计数叠加，`decay_enabled=false` 可关。
- **画质池**：从测活响应的 `vod_remarks/vod_class/vod_tag` 等字段推断 `4k/1080p/720p/sd`，并读取 `tv_play_verify.py` 逐级收集的 HLS `RESOLUTION` 作实测证据（实测优先）。只建有证据且达到 `quality_pool_min_sites` 的池，产物在 `output/quality/`；无证据的档位只写原因，**不猜、不建空池**（与上游「4K 无 2160p 证据暂不建池」一致）。不下载视频、不依赖 ffprobe。
- **分客户端版**：TVBox / 影视仓 / FongMi / OK 共用一份单仓配置（结构兼容，未做真机验证）；猫影视 CatVod 只收 `type=3`/`csp_`/`js` 且带 jar 的站，按 jar 指纹分组，产物在 `output/clients/`。
- **镜像可达性探测**：`mirror_probe=true` 时对 raw/jsdelivr/ghproxy/Gitee 候选做短超时 GET（`mirror_probe_timeout=3`、`mirror_probe_max=24`），写回 `reachable/status/latency_ms/checked_at`；`verified=true` 只代表本轮实测，未测通道保持原样。
- **TLS 审计**：`status.json` 的 `tls_insecure_hosts`（含 `tls_insecure_count`）同步进 Actions 运行摘要的「TLS 降级审计」段，便于直接核对数量与 host。

相关开关都在 `config.json`，默认值即上述行为；`jar_drop_http_unpinned` 设为 `true` 前建议先在测试环境观察一轮熔断结果。离线回归：`python -m unittest -v test_governance test_pipeline_e2e`（35 项；含熔断轮仍生成影视仓多仓的断言）。

---

## 文件说明

| 文件 | 作用 |
|---|---|
| `.github/workflows/subscribe.yml` | 定时任务配置（核心，更新订阅） |
| `.github/workflows/probe-status.yml` | 只跑测活并产出 `status.json` 的独立任务，结果作为 artifact 下载，不改线上订阅 |
| `main.py` | 抓取、测活、去重、分流的主程序 |
| `config.json` | 运行参数（超时、并发、成人处理等） |
| `sources.txt` | 空占位模板，真实源通过 Secrets 注入 |
| `真实源BASE64-填Secrets用.txt` | 真实源的 Base64，**仅用于填 Secrets，不要上传仓库**（已在 .gitignore 排除） |
| `output/subscribe.json` | 主订阅（Top 60），按接入速度排序的最快 60 站，影视仓填此地址流畅不卡；由定时任务自动更新 |
| `output/subscribe_all.json` | 全量订阅，全部存活站按速度排序；站点多但加载较慢，按需选用 |
| `output/status.json` | 机器可读测活摘要（耗时分位数、各层数量、主订阅排行），用于按真实结果调 Top N 和阈值 |
| `governance.py` | 治理层：三态判定、失败记忆/7 天衰减、熔断、原子写、jar pin、画质证据、分客户端版、多仓/徽章/镜像探测 |
| `tv_play_verify.py` | 播放抽查：逐级收集 m3u8 的 AES-128 密钥与 RESOLUTION，结果供画质池与可播判定使用 |
| `output/quality/` | 画质池与证据索引；只含实测/标注有证据的档位 |
| `output/clients/` | 分客户端配置：TVBox 系共用版 + CatVod 按 jar 分组 + 索引 |
| `test_governance.py` / `test_pipeline_e2e.py` | 离线回归测试（31 项单元 + 本地 HTTP 两轮端到端） |
| `check.py` / `web_check.py` | 本地手动测活工具 |
| `discover.py` | 从种子渠道发现新候选源 |

预置的 84 站订阅和线上 Gitee 版本完全一致（已脱敏、HTTP 200 验证过），所以即使定时任务还没跑通，影视仓填上方第六步的链接也能立刻拉到内容。

除 `真实源BASE64-填Secrets用.txt` 外，本文件夹内没有真实源、令牌等敏感数据。
