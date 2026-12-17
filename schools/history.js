const chip = byId("live-chip"), summary = byId("live-summary");

function schoolStatus(data) {
  const s = data.summary;
  const ratio = `${s.ok_sources}/${s.total_sources}`;
  const status = s.status === "current" ? [`${ratio} 可达`, `${ratio} reachable`] : statuses[s.status];
  chip.classList.add(s.status);
  chip.replaceChildren(bi(`最近查询 ${day(data.last_checked)} · ${status[0]}`,
                          `Checked ${day(data.last_checked)} · ${status[1]}`));
  const splits = el("div", "split");
  for (const [area, label] of Object.entries(areas)) {
    splits.append(el("span", "", bi(...label), ` ${s[area + "_ok"]}/${s[area + "_total"]}`));
  }
  const change = data.last_changed ? day(data.last_changed)
    : !s.revision_count ? "—" : data.commits.some(c => c.kind === "migrated")
      ? bi("无可比更新", "No comparable changes") : bi("仅基线快照", "Baseline only");
  summary.replaceChildren(el("div", "metrics",
    metric("最近查询日期", "Last checked", day(data.last_checked), utc(data.last_checked).slice(11)),
    metric("最近规则变更", "Last change", change),
    metric("来源可达性", "Reachable sources", ratio, splits),
    metric("已存档版本", "Archived revisions", `${s.revision_count} commits`)));
  if (s.change_count) {
    summary.append(el("p", "notice", bi("自基线以来监测到官方文本更新，请对照下方变更记录核验。",
      "Official text update detected since baseline — inspect the diff below.")));
  }
}

function snapshot(record, text, observed) {
  return el("div", "", el("p", "byline", official(record), " · ", record.publisher || "", " · ",
    utc(observed), " · #", record.short_sha || record.current_sha.slice(0, 8)),
    el("pre", "snapshot", text));
}

function scopeLine(record) {
  return record.scope ? el("div", "byline", bi("适用范围：", "Scope: "), record.scope) : "";
}

function sourceCard(s) {
  const state = !s.active ? ["已停止追踪", "No longer tracked"]
    : s.latest_result === "failed" ? statuses.unreachable
    : s.latest_result === "incomparable" ? kinds.migrated
    : s.changed_this_run ? kinds.changed : ["最新已核验", "Current"];
  const card = el("article", "track-card",
    el("div", "track-row", badge(s.area, areas[s.area]), official(s), badge(s.latest_result, state)),
    el("div", "byline", s.publisher || "", s.platform ? " · " + s.platform : "",
       s.current_sha ? " · #" + s.current_sha.slice(0, 8) : ""),
    scopeLine(s),
    el("div", "byline", bi("查询 ", "Checked "), day(s.last_checked), " · ",
       bi("最近变更 ", "Last change "), day(s.last_changed)));
  if (s.latest_error) card.append(el("p", "notice", s.latest_error));
  if (s.current_sha) {
    const label = s.latest_result === "failed" || !s.active
      ? ["查看上次成功存档的正文", "View last successful snapshot"]
      : ["查看当前规则正文", "View latest rule text"];
    card.append(disclosure(...label, snapshot(s, s.current_text, s.last_success)));
  } else card.append(el("p", "byline", bi("尚无成功快照。", "No successful snapshot yet.")));
  const log = el("ol", "check-log");
  const results = {baseline: "基线", review: "正文更新", incomparable: "来源迁移", failed: "失败",
                   unchanged: "未变", not_modified: "未修改", markup_only: "仅标记变化"};
  for (const item of s.checks) {
    log.append(el("li", "", utc(item.observed), " · ", bi(`${results[item.result]} · ${item.result}`, item.result),
      item.short_sha ? " · #" + item.short_sha : "", item.error ? " · " + item.error : ""));
  }
  card.append(disclosure(`检查日志（最近 ${s.checks.length} 次）`, `Check log (last ${s.checks.length})`, log));
  return card;
}

function diffView(compact, expand) {
  const host = el("div", "diff");
  const full = el("input");
  full.type = "checkbox";
  const toggle = el("label", "byline", full, bi("完整上下文（关闭则仅看变更附近）", "Full context"));
  function draw() {
    host.replaceChildren();
    const hunks = full.checked ? groupDiff(expand(), true) : compact;
    if (!hunks.length) host.append(bi("两版正文相同。", "The texts are identical."));
    for (const hunk of hunks) {
      host.append(el("div", "hunk", hunk.header));
      for (const line of hunk.lines) {
        const sign = {add: "+", del: "−", ctx: " "}[line.type];
        host.append(el("div", "diff-line " + line.type,
          el("span", "", line.old_no ?? ""), el("span", "", line.new_no ?? ""),
          el("span", "", sign), el("span", "", line.text)));
      }
    }
  }
  full.onchange = draw;
  draw();
  return el("div", "", toggle, host);
}

function compareView(commits, current, snapshots) {
  if (commits.length < 2) return bi("同一来源至少需要两个版本。", "Two revisions of this source are needed.");
  function picker(selected) {
    const select = el("select");
    for (const c of commits) {
      const option = el("option", "", `${utc(c.observed)} · #${c.short_sha} · ${c.commit_id}`);
      option.value = c.commit_id;
      option.selected = c === selected;
      select.append(option);
    }
    return select;
  }
  const target = current.parent_commit_id ? current : commits[0];
  const a = picker(commits.find(c => c.commit_id === target.parent_commit_id)), b = picker(target);
  const output = el("div");
  function update() {
    const text = select => snapshots[commits[select.selectedIndex].text_sha];
    const diff = compareLines(text(a), text(b));
    output.replaceChildren(stats(diff), diffView(groupDiff(diff.lines, false), () => diff.lines));
  }
  a.onchange = b.onchange = update;
  update();
  return el("div", "compare", el("label", "", bi("基准 A ", "Base A "), a),
    el("label", "", bi("目标 B ", "Target B "), b), output);
}

function showRevision(data, commit) {
  const pane = byId("revision"), modes = el("div", "filters"), body = el("div");
  const related = data.commits.filter(c => c.source_key === commit.source_key);
  const parent = related.find(c => c.commit_id === commit.parent_commit_id);
  const text = data.snapshots[commit.text_sha];
  function display(mode) {
    body.replaceChildren();
    if (mode === "compare") body.append(compareView(related, commit, data.snapshots));
    else if (mode === "snapshot" || !parent) {
      if (mode === "diff") body.append(el("p", "", bi("首份存档快照，尚无前版可对比。",
        "This is the initial archived snapshot. No earlier version is available.")));
      body.append(snapshot(commit, text, commit.observed));
    } else {
      body.append(el("p", "num", `#${parent.short_sha} → #${commit.short_sha} `, stats(commit.stats)));
      if (commit.kind === "migrated") {
        body.append(el("p", "notice", bi("最终网址或解析方法已更换，不宜直接推断规则变化。",
          "The destination or parser changed. This is not necessarily a rule change.")));
      }
      body.append(diffView(commit.diff, () => expandDiff(data.snapshots[parent.text_sha], commit.diff)));
    }
  }
  filters(modes, {diff: ["变更对比", "Diff"], snapshot: ["历史规则全文", "Snapshot"],
                  compare: ["任意两版对比", "Compare A..B"]}, display);
  pane.replaceChildren(official(commit), scopeLine(commit), el("div", "byline", utc(commit.observed), " · #", commit.short_sha),
    disclosure("核验日期", "Verification dates", el("div", "num", commit.verified_dates.join(" · "))),
    modes, body);
  display("diff");
}

function history(data, area) {
  const rail = byId("rail"), pane = byId("revision"), cards = byId("source-list");
  const sources = data.sources.filter(s => area === "all" || s.area === area);
  const keys = new Set(sources.map(s => s.source_key));
  const commits = data.commits.filter(c => keys.has(c.source_key));
  cards.replaceChildren(...sources.map(sourceCard));
  if (!sources.length) cards.append(bi("此分类暂无登记来源。", "No registered sources in this category."));
  rail.replaceChildren();
  pane.replaceChildren(bi("尚无存档版本。", "No archived revisions yet."));
  let selected;
  for (const c of commits) {
    const n = c.verified_count, date = day(c.last_verified);
    const node = el("button", "commit " + c.kind, commitLabel(c),
      el("span", "byline", utc(c.observed)), el("strong", "", c.title),
      el("span", "byline", bi(`已核验 ${n} 次（至 ${date}）`, `Verified ${n} times (through ${date})`)));
    node.onclick = () => {
      if (selected) selected.setAttribute("aria-pressed", "false");
      selected = node;
      selected.setAttribute("aria-pressed", "true");
      showRevision(data, c);
    };
    node.setAttribute("aria-pressed", "false");
    rail.append(node);
    if (!selected) node.click();
  }
  rail.scrollTop = 0;
}

const slug = byId("tracking").dataset.schoolSlug;
readLive(`../live/schools/${encodeURIComponent(slug)}.json`).then(data => {
  schoolStatus(data);
  filters(byId("source-filters"), {all: ["全部", "All"], ...areas}, key => history(data, key));
  history(data, "all");
  byId("live-explorer").hidden = false;
}).catch(() => {
  chip.replaceChildren(bi("动态追踪 · 暂无数据", "Live tracking · Unavailable"));
  summary.replaceChildren(bi("暂时无法读取动态记录，请联网访问已发布的网站或稍后重试。下方仍可查阅经核验的采集原文。",
    "Live records are unavailable. Open the published site online or try again later. The audited text remains below."));
});
