# B1：官方来源观测

后台每周检查登记的公开来源。**观测到网页变动不等于确认校规修订。** 采集器不调用模型、不改写 `univ/`、图谱或站点。当前公开结论仍以页面列出的采集范围和时间为准。

## 清单与离线测试

在仓库根目录使用 Python 3.12 或更新版本：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r monitor/requirements.txt
.venv/bin/python -m unittest discover -s monitor
.venv/bin/python monitor/sources.py > monitor/sources.json
```

原 30 校从 `univ/` 的来源字段读取（如有 `univ/full/` 完整稿则优先读取），不把正文中的链接当成政策来源。补充学校和招生资料以 `expansion/academic-index.json`、`admissions/application-index.json` 的来源数组为准。平台来源单列。同一 URL 只检查一次，每次观测都存当时的全部来源关系。清单变动时核对新增域名、跳转目标及适用范围后再部署；不要自动收录任意链接。

## 部署与运行

- 公开站：将 `tools/check_site.py` 检查通过的 `docs/` HTML 按原目录放入 `/var/www/ai.policy.nestudy.cn/` 的新版本子目录。在同一文件系统原子切换 `current` 符号链接，保留前一版以便回退。只部署 HTML，不要将仓库根目录、数据库或依赖设为站点根目录。
- Caddy：`ai.policy.nestudy.cn.caddy` 放入已被主配置引入的 `/etc/caddy/sites/`。先验证完整配置，再平滑加载。公网 HTTP 跳 HTTPS；本机可用 `curl --resolve ai.policy.nestudy.cn:80:127.0.0.1 http://ai.policy.nestudy.cn/` 核对源站。保留 404 状态和学校别名路由。`docs/CNAME` 留给 Pages。
- 采集：将 `monitor.py`、`fetch.py` 和核对过的 `sources.json` 安装到 `/opt/aischool/`。将 `python3 -m pip install --only-binary=:all: --no-compile --target monitor/lib -r monitor/requirements.txt` 在空目标目录生成的纯 Python 依赖部署到 `/opt/aischool/lib/`。程序与依赖由管理员持有，服务只能读取。
- 调度：将同目录 `.service`、`.timer` 安装到 `/etc/systemd/system/`，用 `systemd-analyze verify` 验证后执行 `systemctl daemon-reload`、`systemctl enable --now aischool-monitor.timer`。每周起点加随机延迟以错峰，错过的计划会补跑。`systemctl start --no-block aischool-monitor.service` 可手动建立首轮基线。不另启 cron 或并发采集。

使用明确的 `AISchoolObservatory` 身份；并发上限 3，同主机串行，至少间隔 2 秒并遵守更长的抓取间隔。遵守 robots 规则，遇到服务器限流会暂停该主机本批后续访问。仅跟随 HTTPS 同主机或清单中已记录的最终主机。来源文件上限 16 MiB；不模拟登录或执行页面脚本。动态加载、扫描件、重定向、访问受阻和网络故障可能造成覆盖缺口。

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
| `incomparable` | 最终 URL 或解析器版本发生变化，需重新核对来源或口径 |
| `failed` | 未取得可比较版本，不能推断规则被删除；保留上次成功版本 |

`checks.id` 标识观测，`previous` 指向同来源前一条成功观测，`observed` 是 UTC 观测时间。`refs` 中的来源日期是登记材料中的描述，`modified` 是 HTTP 元数据，**两者都不自动作为生效日**。`raw_sha` 和 `text_sha` 分别指向 `objects` 中按 SHA-256 去重、zlib 压缩的原件与 UTF-8 正文。回到曾经出现的文本也会产生新的观测记录。改变提取口径时同步更新 `fetch.PARSER`。

展示历史变化时，用两个观测编号取回前后版本，对照原件核实措辞、发布单位、适用范围与申请季。只发布必要的短引文、官方 URL、观测时间和版本标识；生效日未明示时标为未知。不要对外开放整库、原始 HTML/PDF 或私有查询接口。

## 持久化与回退

`systemd` 以动态用户维护权限为 `0700` 的 `/var/lib/aischool/`。只读报告不会创建数据库。单条观测及对应原件、正文同事务提交，批次中断时 `runs.finished` 留空。可用空间不足 2 GiB 时停止采集，不自动删除历史。

备份使用 SQLite 在线备份接口（例如 `sqlite3` 的 `.backup`），目标为站点外新建的私有路径，限制权限并检查 `PRAGMA integrity_check`。恢复时先停用定时器、等待当前批次结束，保留现库备份，验证副本后以原权限和属主恢复 `history.sqlite3`，再启用定时器。只停用后续检查可用 `systemctl disable --now aischool-monitor.timer`。网站回退仅需切回前一版 `current`，采集程序回退不覆盖状态目录。
