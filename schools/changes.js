function language(lang, save) {
  document.documentElement.dataset.lang = lang;
  for (const code of ["zh", "en"]) byId("b-" + code).setAttribute("aria-pressed", String(lang === code));
  if (save) { try { localStorage.setItem("guidelines-lang", lang); } catch {} }
}
let saved;
try { saved = localStorage.getItem("guidelines-lang"); } catch {}
language(saved === "en" ? "en" : "zh");
byId("b-zh").onclick = () => language("zh", true);
byId("b-en").onclick = () => language("en", true);

function overview(data) {
  const run = data.latest_run;
  const runs = el("ol", "run-log");
  for (const r of data.recent_runs) {
    runs.append(el("li", "", `#${r.id} · ${utc(r.finished)} · ${r.ok}/${r.expected} `,
      bi(`可达 · ${r.failed} 失败 · ${r.changed} 更新 · ${r.incomparable} 迁移`,
         `reachable · ${r.failed} failed · ${r.changed} changed · ${r.incomparable} migrated`)));
  }
  byId("status").replaceChildren(
    el("div", "num", bi("最近查询结束 ", "Last check completed "), utc(run.finished)),
    el("div", "metrics", metric("监测学校", "Universities", String(run.total_schools)),
       metric("来源可达性", "Reachable sources", `${run.ok} / ${run.expected}`),
       metric("已存档版本", "Archived revisions", String(data.total_commits)),
       metric("累计文本变更", "Text changes", String(data.total_changes))),
    disclosure("最近检查批次", "Recent runs", runs));
}

function universityLink(school, ...content) {
  const link = el("a", "", ...content);
  link.href = `${encodeURIComponent(school.slug)}/#tracking`;
  return link;
}

function entry(c) {
  const badges = el("div", "school-links track-row");
  for (const s of c.schools) {
    const link = universityLink(s, s.short);
    link.className = "badge";
    badges.append(link);
  }
  const preview = el("div", "preview");
  for (const line of c.excerpt_diff) {
    preview.append(el("span", line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "", line));
  }
  if (!c.excerpt_diff.length) preview.append(bi("正文相同。", "Identical text."));
  const item = el("article", "commit " + c.kind, commitLabel(c),
    el("div", "byline", utc(c.observed), " · ", c.publisher || ""), official(c));
  if (c.platform) item.append(el("div", "byline", c.platform, " · ",
    bi("共享规则，不代表各校独立发布的政策。", "Shared rules, not independently issued by each university.")));
  item.append(badges, disclosure(c.kind === "initial" ? "预览基线" : "预览差异",
    c.kind === "initial" ? "Preview baseline" : "Preview diff", preview));
  return item;
}

function university(s) {
  return universityLink(s,
    el("span", "track-row", el("span", "num", "#" + String(s.num).padStart(2, "0")),
       el("strong", "", s.short), badge(s.status, statuses[s.status])),
    el("span", "byline", s.zh), el("span", "byline", bi("最近查询 ", "Checked "), day(s.last_checked)),
    el("span", "byline", `${s.ok_sources}/${s.total_sources} `, bi("可达", "reachable"),
       ` · ${s.revision_count} `, bi("个版本", "revisions")));
}

function dashboard(data, log) {
  overview(data);
  let category = "all", status = "all", order = "num";
  const query = byId("query");
  const names = new Map(data.schools.map(s => [s.id, [s.id, s.short, s.zh, s.slug, s.en].join(" ").toLowerCase()]));
  const sort = {
    num: (a, b) => a.num - b.num,
    last_checked: (a, b) => (b.last_checked || "").localeCompare(a.last_checked || ""),
    last_changed: (a, b) => (b.last_changed || "").localeCompare(a.last_changed || ""),
    revision_count: (a, b) => b.revision_count - a.revision_count,
    reachable: (a, b) => b.ok_sources / (b.total_sources || 1) - a.ok_sources / (a.total_sources || 1)
  };
  function render() {
    const q = query.value.trim().toLowerCase();
    const matches = s => names.get(s.id)?.includes(q);
    const relevant = new Set();
    const commits = log.commits.filter(c => {
      const source = [c.url, c.final_url, c.title, c.publisher, c.platform].join(" ").toLowerCase().includes(q);
      if (source) for (const s of c.schools) relevant.add(s.id);
      return (source || c.schools.some(matches)) &&
        (category === "all" || c.area === category || c.kind === category);
    });
    byId("log-count").replaceChildren(bi(
      `共 ${log.total_commits} 个版本 · 最近 ${log.commits.length} 个中匹配 ${commits.length} 个`,
      `${commits.length} matches among the latest ${log.commits.length} of ${log.total_commits} revisions`));
    const list = byId("commits");
    list.replaceChildren();
    let offset = 0;
    function more() {
      for (const c of commits.slice(offset, offset + 20)) list.append(entry(c));
      offset += 20;
      if (offset < commits.length) {
        const button = el("button", "more", bi("显示更多 ↓", "Show more ↓"));
        button.onclick = () => { button.remove(); more(); };
        list.append(button);
      }
    }
    more();
    const schools = data.schools.filter(s => (status === "all" || s.status === status) &&
      (matches(s) || relevant.has(s.id))).sort(sort[order]);
    const matrix = byId("universities");
    matrix.replaceChildren(...schools.map(university));
    if (!schools.length) matrix.append(bi("无匹配学校。", "No matching university."));
  }
  filters(byId("log-filters"), {all: ["全部", "All"], changed: ["仅规则变更", "Changes only"], ...areas},
    key => { category = key; render(); });
  filters(byId("status-filters"), {all: ["全部", "All"], ...statuses}, key => { status = key; render(); });
  filters(byId("sort"), {num: ["按编号", "By number"], last_checked: ["最近查询", "Last checked"],
    last_changed: ["最近变更", "Last change"], revision_count: ["版本最多", "Most revisions"],
    reachable: ["可达率最高", "Most reachable"]}, key => { order = key; render(); });
  query.oninput = render;
  render();
  byId("dashboard").hidden = false;
}

Promise.all([readLive("live/summary.json"), readLive("live/timeline.json")])
  .then(([summary, log]) => dashboard(summary, log))
  .catch(() => byId("status").replaceChildren(bi(
    "暂时无法读取动态记录，请访问已发布的网站或稍后重试。主页仍提供已核验的静态研究。",
    "Live records are unavailable. Visit the published site or try again later. Audited research remains on the home page.")));
