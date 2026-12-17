# B1a：官方来源观测与动态追踪

后台每周检查登记的公开来源。**观测到网页变动不等于确认校规修订。** 采集器不调用模型、不改写 `univ/`、图谱或站点。当前公开结论仍以页面列出的采集范围和时间为准。

## 清单与离线测试

在仓库根目录使用 Python 3.12 或更新版本。采集优先使用支持 HTTP/2 和压缩解码的 `curl`（用 `curl -V` 核对）：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r monitor/requirements.txt
.venv/bin/python -m unittest discover -s monitor
.venv/bin/python monitor/sources.py > monitor/sources.json
.venv/bin/python monitor/publish.py --build-meta monitor/school_meta.json
```

原 30 校从 `univ/` 的来源字段读取（如有 `univ/full/` 完整稿则优先读取），不把正文中的链接当成政策来源。补充学校和招生资料以 `expansion/academic-index.json`、`admissions/application-index.json` 的来源数组为准。平台来源单列。同一 URL 只检查一次，每次观测都存当时的全部来源关系。清单变动时核对新增域名、跳转目标及适用范围后再部署；不要自动收录任意链接。

`overrides.json` 是人工复核的增量清单，编号对应 B1 首轮 `checks.id`。`overrides` 按原网址登记已验证的 HTTPS 迁址、最终地址、公开数据路径或传输选择；`robots_reviews` 仅登记逐条复核的特殊响应和精确路径；`retired` 记录停止访问的原因（包括待核实使用条款的 NUS 图书馆）；`additions` 补充逐项核验的来源，必填发布单位、适用范围、来源性质和收录理由。编译时保留 `original_url`、`migration_note` 等溯源信息，不改原研究材料。B1a 清单从 224 个网址停用 4 个、新增 38 个，共 258 个，校内与申请分别要求覆盖 `01`–`52`。JHU Imagine 的 robots 已转向 ILLD 首页；按 Hub 的 2025 年站点地图、canonical 标签、正文和 IT@JH 政策链接，改用[同名原始公告](https://hub.jhu.edu/at-work/2025/05/29/next-chapter-of-ai-at-johns-hopkins/)，不是把首页当作公告。

清单覆盖、当次可达、存在适用的 AI 规则是三件事。单校页面标出每个来源的适用范围。例如早稻田大学英文学专业的禁用规定只适用于指定论文与报告；UC Education Abroad Program 的早稻田申请流程仅适用于 UC 交换生，不说明该校学位申请的 AI 要求。Common App 的学校专页与 QuestBridge 的分校申请要求按具体申请渠道登记，不当作校方普遍适用的规则。学校级可达数不能代替逐网址的检查结果。

## 采集与提取

- `curl -q --http2 --compressed` 使用默认 TLS 校验，允许协商 HTTP/1.1。明确标识 `AISchoolObservatory`，发送内容类型和语言偏好；不自动跟随跳转，仅按来源检查 HTTPS 同主机或已登记的最终主机。连接限时 10 秒，每次请求限时 25 秒，解压后正文最多 16 MiB。每批最多 3 个工作线程，同主机串行，间隔至少 2 秒；遵守更长的 `Crawl-delay` 和 `Request-rate`，超过 120 秒则停止访问。HTTP 429 或任何 `Retry-After` 会停止本批该主机后续访问，跳过的来源不记作已收到同样的 HTTP 状态。
- 本机 `curl` 不存在或缺少所需功能且没有 HTTP 响应时，用 `curl_cffi` 沿用默认采集身份。当前主机的 robots 或正文遇到 202/403/405/406 或可识别的挑战页时，最多切换一次至 `curl_cffi` 的标准 Chrome 配置，并用 `X-Observatory` 标识采集器。保留 TLS 校验、逐跳检查和相同的时间、体积限制。切换后先复查 robots；两次可读规则都须允许，采用更长的访问间隔。限流、交互验证、认证要求和明示禁止均不会触发重试。Blogger 的 `www.google.com/sorry/` 不跟随也不记录临时参数。
- UNC 招生的原申请题目路径及新生申请页曾触发 `403 + Retry-After`。增量清单标注这两条路径与审核方 AI FAQ 的 `document_transport`，在**新批次**中先校验两层 robots 再直接用第二层取正文，以免反复触发已知拒绝；仍遵守 10 秒间隔，不访问禁抓的分类目录，已触发退避时不得切换。
- `Protego` 按主机检查 `robots.txt`，发送 `Accept: text/plain, */*;q=0.1`；常规 404/410 视为文件缺失。Tisch 的确切 `/robots.txt` 把纯文本标成 HTML，只有指令格式通过验证才交给 `Protego`，照常执行禁止项。`fetch.ROBOTS_SOFT_404` 只认可两个 Emory 主机到指定 S3 错误页和 Georgia Tech 招生网站到 `/404page` 的核验跳转链，须再次确认 HTML 为 404 而非拒绝或验证页。
- 2026-12-17 本地核验：早稻田 `www.waseda.jp/robots.txt` 两层都返回 Cloudflare 的 `Attention Required!` 403 无指令页，但五份公开资料均有有效正文。仅在第二层仍匹配该主机、状态、服务器和错误页特征且没有指令或交互验证时，限清单中的五个完整路径及一个核验跳转，间隔 5 秒。每批重读 robots，绝不将该例外扩展到新路径或未知响应。Oxford 可读规则允许三个登记路径，须间隔 20 秒，无需例外。Vanderbilt 招生 `/robots.txt` 是 AmazonS3 HTTP 200、118 字节的内嵌 403；对照 `/nonexistent-s3-missing-check-98765` 返回 404、108,458 字节，不能判定 robots 缺失，不放行。
- `b1a.1` 保留导航容器内的标签页正文，对比 `main`、布局区、`body` 与完整文档，兼顾标题单独成栏和正文落在 `body` 外的页面。仅 Common App 欺诈政策与 UChicago 两个申请页面采用登记的同源 HTTPS `data_url`，人读页面与数据路径都须通过 robots 检查。按 `expected_path` 和 `data_format` 限定 Gatsby 的页面记录，不索引站点集合。原件保存 JSON，`final_url` 仍指向人读页面。PDF 由独立的 `pypdf` 子进程提取，限时 45 秒。不模拟登录、不执行页面脚本。

### 隔离复测

在不含生产数据库的独立目录，用重新编译的 `sources.json`、Run 2 原始清单和下方准备的 Linux 依赖运行（`fetch.py` 和 `monitor.py` 放在当前目录）：

```sh
PYTHONPATH=lib python3 -BS monitor.py canary sources.json b1a-canary-v2.raw.json
```

该命令不打开 SQLite、不归档或发布，只逐条向标准输出写私有 JSON Lines。先核对 `failures`、`other_successes`、`recovered_and_added` 与新清单一一对应（迁址按 `original_url` 对应），再按主机分组三线程复测全量。原成功项记 `retained` 或 `regression`（有回退时退出码非零）；原失败项记 `still_failed`、`curl`、`curl_cffi` 或 `canonical`（迁址优先，不重复统计）。恢复项附最终 URL、字符数、传输方式和短摘录，须人工核实，不以 HTTP 200 或出现 “AI” 字样推定政策。不同出口的结果不可替代服务器复测。

以下路径在 2026-12-17 本地两层复测时仍未取得可读 robots。表中服务器列**仅指 Run 2**，不是新版本的服务器实测。相同主机复用首次 robots 结果，没有向每个路径重复发请求；没有证据说明这些来源已失效，全部留在清单。

| 主机与路径 | Run 2 服务器 robots / 本地 robots | 已有范围不同的材料 |
|---|---|---|
| `admissions.vanderbilt.edu/apply/first-year-process` | 两者均为 HTTP 200 内嵌 403，见上文 S3 对照 | 研究生院、QuestBridge 不含该本科 AI FAQ |
| `admission.virginia.edu/node/1146`、`/faq` | 两者均为 Cloudflare 403 | UVA 新闻、招生官博客与 QuestBridge 不能代替 AI 答案及 FAQ 索引 |
| `www.nyu.edu/faculty/teaching-and-learning-resources/Student-Learning-with-Generative-AI.html` | AWS WAF 405 人机验证 / AWS WAF 202 | Steinhardt 与图书馆资料不等同全校学生指引 |
| `www.nyu.edu/admissions/undergraduate-admissions/how-to-apply.html`、`/admissions/undergraduate-admissions/how-to-apply/application-authenticity.html` | 同上 | Silver 公报只引用真实性要求并链接原文；Tisch、Wagner 仅适用于各自项目 |
| `www.wellesley.edu/admission-aid/apply/first-year-applicants`、`/admission-aid/apply/application-advice` | 两者均为 Cloudflare 403 | Common App、QuestBridge 只说明申请渠道，未核实同等校方 AI 规则 |

另有 `admissions.unc.edu/application-prompts-for-2025-2026/`：Run 2 为 HTTP 403 退避，本地可读 robots，题目页跳转至 `/application-prompts-for-2026-2027/`，但目标返回 Varnish 403、`Retry-After: 0`。未核实新正文，不直接换址。新生申请页不等同题目页。`admissions.unc.edu/faqs/does-undergraduate-admissions-use-ai-and-why/` 在 Run 2 和本地全量复测中均因同主机退避跳过；独立复核取得 492 字符，当前答复与九月资料不同，需人工核验，不可推论申请人用法。题目页现标 `check_last`，将已知易触发退避的请求排在其他来源之后；局部复测时 FAQ 自身也曾返回 403 退避，不保证该主机始终可读。

2026-12-17 本地全量复测（调整上述检查顺序前）：Run 2 的 40 项中 10 项普通 curl 可读、19 项第二层可读、1 项通过 JHU 迁址恢复（实际使用第二层，单列），10 项仍失败。原可达的 218 项中 217 项成功，`https://uvaapplication.blogspot.com/2026/09/customizing-common-app-essay-for-uva.html` 间歇跳转至 Google 验证页，未跟随。合计 **247/258**，退出码 1。该博客局部复测又取得 6,244 字符，不能据此改写整批计数。未在服务器重新测量，未部署浏览器或改动服务资源限制。

## 部署与运行

- 公开站：将 `tools/check_site.py` 检查通过的 `docs/` HTML 按原目录放入 `/var/www/ai.policy.nestudy.cn/` 的新版本子目录。在同一文件系统原子切换 `current` 符号链接，保留前一版以便回退。只部署 HTML，不要将仓库根目录、数据库或依赖设为站点根目录。
- Caddy：`ai.policy.nestudy.cn.caddy` 放入已被主配置引入的 `/etc/caddy/sites/`。先验证完整配置，再平滑加载。公网 HTTP 跳 HTTPS；本机可用 `curl --resolve ai.policy.nestudy.cn:80:127.0.0.1 http://ai.policy.nestudy.cn/` 核对源站。保留 404 状态和学校别名路由。`docs/CNAME` 留给 Pages。
- 采集与发布：将 `monitor.py`、`fetch.py`、`publish.py` 和核对过的 `sources.json`、`school_meta.json` 安装到 `/opt/aischool/`。依赖按下方步骤单独准备。程序、配置、依赖和所在目录须由管理员持有，采集用户只能读取。先按下方「服务接入」准备发布目录并核实授权。
- 调度：将同目录 `.service`、`.timer` 安装到 `/etc/systemd/system/`，用 `systemd-analyze verify` 验证后执行 `systemctl daemon-reload`、`systemctl enable --now aischool-monitor.timer`。每周起点加随机延迟以错峰，错过的计划会补跑。`systemctl start --no-block aischool-monitor.service` 可手动建立首轮基线。不另启 cron 或并发采集。

### Linux x86_64 离线依赖（CPython 3.12）

`requirements.txt` 已锁定第二层所需的 `curl-cffi` 及配套的 `cffi`、`pycparser`、`certifi`。其中有原生扩展，不能复制 macOS 的环境。在联网构建机下载目标平台 wheel：

```sh
.venv/bin/python -m pip download --only-binary=:all: --platform manylinux_2_17_x86_64 \
  --platform manylinux2014_x86_64 --implementation cp --python-version 3.12 --abi cp312 \
  -r monitor/requirements.txt -d .venv/linux-wheels
```

核验并将 wheel 和清单带到同架构的 Linux 构建环境，在空目录离线安装，使用该环境的 Python 3.12：

```sh
.venv/bin/python -m pip install --no-index --find-links .venv/linux-wheels --only-binary=:all: \
  --no-compile --target monitor/lib -r monitor/requirements.txt
PYTHONPATH=monitor/lib python3 -BS -c 'import bs4, protego, pypdf, curl_cffi'
```

将验证过的 `monitor/lib/` 作为完整版本部署到 `/opt/aischool/lib/`，保留 wheel 自带的动态库和目录结构。服务通过 `PYTHONPATH` 加载，不使用系统包管理器，也不往系统 Python 安装依赖。

本次升级不改依赖版本、数据库或 systemd 单元。先在隔离目录确认 `curl-cffi==0.17.1` 及其依赖齐全；缺失时按上文构建整套 `lib/`。仅在复测通过且获准上线后，等待当前任务结束，备份并一起替换 `/opt/aischool/` 下的 `fetch.py`、`monitor.py`、重新编译的 `sources.json` 及必要的 `lib/`。不需要部署 `overrides.json`、测试基准或浏览器。下次运行前检查文件属主和服务可读性；回退使用同一套旧文件，不回滚历史库。

## 私有查询与历史引用

```sh
systemctl list-timers aischool-monitor.timer --no-pager
sudo journalctl -u aischool-monitor.service -n 20 --no-pager
sudo env PYTHONPATH=/opt/aischool/lib python3 -BS /opt/aischool/monitor.py report
sudo env PYTHONPATH=/opt/aischool/lib python3 -BS /opt/aischool/monitor.py history https://ist.mit.edu/ai-guidance
```

`report` 列出最近批次、失败和上次成功时间、分场景至少一个来源成功的学校数及历次待复核记录。`history` 按登记 URL 输出 JSON Lines。把上一条命令的 `history URL` 换成 `text 观测编号` 可读当时的正文，换成 `diff 观测编号` 可与该来源上一次成功观测对照（跳过中间的失败）。没有前版就不能判断变化。

| 结果 | 含义 |
|---|---|
| `baseline` | 首次取得有效正文，不据此推断发布时间 |
| `not_modified` / `unchanged` | HTTP 条件请求返回 304，或原件和正文均相同 |
| `markup_only` | 原件变化，提取正文相同 |
| `review` | 同一最终 URL、同一解析口径下正文不同，等待人工核对 |
| `incomparable` | 最终 URL 变化，或解析器升级且正文发生变化；仅升级解析器而正文与最终 URL 相同，不生成迁移版本 |
| `failed` | 未取得可比较版本，不能推断规则被删除；保留上次成功版本 |

`checks.id` 标识观测，`previous` 指向同来源前一条成功观测，`observed` 是 UTC 观测时间。`refs` 中的来源日期是登记材料中的描述，`modified` 是 HTTP 元数据，**两者都不自动作为生效日**。`raw_sha` 和 `text_sha` 分别指向 `objects` 中按 SHA-256 去重、zlib 压缩的原件与 UTF-8 正文。回到曾经出现的文本也会产生新的观测记录。改变提取口径时同步更新 `fetch.PARSER`。

展示历史变化时，用两个观测编号取回前后版本，对照原件核实措辞、发布单位、适用范围与申请季。研究结论只引用必要的短引文；生效日未明示时标为未知。不要对外开放整库、原始 HTML/PDF 或私有查询接口。

## 动态追踪与本地预览

在仓库根目录运行，`--db` 指向站点目录以外的本地归档。HTML 与 JSON 可独立更新；缺少 JSON 或直接打开本地 HTML 时仍可阅读静态研究。

```sh
python3 tools/build_schools.py
python3 tools/build_changes.py
python3 tools/build_home.py
python3 tools/check_site.py
python3 monitor/publish.py --build-meta monitor/school_meta.json
python3 monitor/publish.py --db monitor/history.sqlite3 --out docs/live
python3 tools/serve.py
```

`publish.py` 只用标准库，以 `mode=ro` 读取已完成批次，校验正文 SHA-256，按文件原子替换，最后写 `summary.json`。默认从研究库生成元数据；服务器只需脚本与 `--meta` 指定的 `school_meta.json`，学校、申请渠道或采集日期变化后需重新生成。`docs/live/` 和部署输入不入 Git。**导出包含历史正文，不只是引文。** 上线前逐来源核实再发布许可、内容范围与错误信息是否适合公开；未获许可的材料保留在私有归档。

`b1a.1` 接口（时间均为 UTC，观测日不是生效日）：

- `summary.json`：最近 20 批、各校与平台状态、去重后的全站版本数和文本更新数。校内、申请的批次覆盖数按有明确学校关联的成功引用统计。单校可达性分校内、申请、共享平台三类，网址不重复；已退出清单的来源保留历史、不计当前可达性。本批有文本变化时优先标为「有更新」，仍显示实际可达数。共享平台只说明申请路径，不是校方独立规定；UC 按索引、UCAS 按英国学校、Common App 按 `COMMON_APP_CONTEXT` 明列的渠道关联。Georgetown 的核验依据是校方独立表单，未核验另一渠道的签名页，故不自动关联 Common App。
- `timeline.json`：最近 500 个版本与简短差异预览。`initial` 是基线；`changed` 是待核验的正文变化；`migrated` 对应 `incomparable`，单独列出。平台只计一次。
- `schools/<slug>.json`、`schools/platforms.json`：各来源最近 52 次检查、全部版本及行号差异。`commit_id` 由首次观测编号标识，`parent_commit_id` 指向前一版本；`snapshots[text_sha]` 存完整正文，回退复用对象。失败不覆盖最后成功版本。当前正文预览超过 300 KiB 时截断并标注，不影响历史全文。自动观测不改写人工复核的 A5b 编码。

### 服务接入（部署时）

`/live/*` 从独立于 `current` 的 `/var/www/ai.policy.nestudy.cn/live/` 提供，缓存 300 秒。启动服务前创建专用输出目录和 `schools/` 子目录，均由 `root:root` 持有，权限 `0755`，Caddy 只读。`aischool-monitor.service` 中：

```ini
[Service]
ReadWritePaths=/var/www/ai.policy.nestudy.cn/live
ExecStartPost=+/usr/bin/python3 -BS /opt/aischool/publish.py --db /var/lib/aischool/history.sqlite3 --meta /opt/aischool/school_meta.json --out /var/www/ai.policy.nestudy.cn/live
```

`ExecStart` 以 `DynamicUser=yes` 的非特权用户运行，`ProtectSystem=strict` 下持久写入仅限 `StateDirectory=aischool` 提供的 `/var/lib/aischool/`（`0700`）。`ReadWritePaths` 允许挂载为可写，不赋予文件权限；上述属主与权限使采集用户仍不能写 `live`。

仅当采集成功退出后才执行 `ExecStartPost`。`+` 只让该命令以完整特权运行，可读取动态用户的私有归档；它不是只读沙箱，须确保发布脚本、依赖、元数据与输出目录不可由采集用户修改。`publish.py` 用 SQLite `mode=ro` 只读事务取已完成批次，在 `live` 内逐文件原子发布 `0644` JSON，不复制原始文件或数据库。已停用且从未有有效快照的网址不再展示；有历史版本的继续保留。若整批采集失败则不自动发布，保留原有 JSON。部署前验证完整 Caddy 与 systemd 配置，核对 `/live/summary.json`、不存在的 JSON 返回 404、学校别名仍可跳转。

## 持久化与回退

`systemd` 以动态用户维护权限为 `0700` 的 `/var/lib/aischool/`。只读报告不会创建数据库。单条观测及对应原件、正文同事务提交，批次中断时 `runs.finished` 留空。可用空间不足 2 GiB 时停止采集，不自动删除历史。

备份使用 SQLite 在线备份接口（例如 `sqlite3` 的 `.backup`），目标为站点外新建的私有路径，限制权限并检查 `PRAGMA integrity_check`。恢复时先停用定时器、等待当前批次结束，保留现库备份，验证副本后以原权限和属主恢复 `history.sqlite3`，再启用定时器。只停用后续检查可用 `systemctl disable --now aischool-monitor.timer`。网站回退仅需切回前一版 `current`，采集程序回退不覆盖状态目录。
