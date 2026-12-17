// Shared, dependency-free views. All archive content goes through text nodes.
const byId = id => document.getElementById(id);
const day = value => value ? value.slice(0, 10) : "—";
const utc = value => value ? value.slice(0, 19).replace("T", " ") + " UTC" : "—";
const areas = {campus: ["校内", "Campus"], admissions: ["申请", "Admissions"], platform: ["共享平台", "Platform"]};
const kinds = {initial: ["基线", "Initial"], changed: ["文本更新", "Changed"], migrated: ["来源迁移", "Migrated"]};
const statuses = {changed: ["有更新", "Updated"], current: ["最新", "Current"],
                  partial: ["部分受限", "Partial"], unreachable: ["暂不可达", "Unreachable"]};

async function readLive(path) {
  if (location.protocol === "file:") throw new Error("Offline");
  const response = await fetch(path);
  if (!response.ok) throw new Error("Unavailable");
  const data = await response.json();
  if (data.schema_version !== "b1a.1") throw new Error("Unsupported archive");
  return data;
}

function el(tag, cls, ...content) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...content);
  return node;
}

function bi(zh, en) {
  const a = el("span", "", zh), b = el("span", "", en);
  a.lang = "zh";
  b.lang = "en";
  const fragment = document.createDocumentFragment();
  fragment.append(a, b);
  return fragment;
}

function official(record) {
  const link = el("a", "official", record.title || record.url, " ↗");
  const url = record.final_url || record.url;
  if (/^https?:\/\//i.test(url)) link.href = url;
  link.rel = "noopener noreferrer";
  link.target = "_blank";
  return link;
}

function metric(zh, en, value, detail = "") {
  return el("div", "metric", bi(zh, en), el("b", "", value), detail);
}

function badge(value, label) {
  return el("span", "badge " + value, bi(...label));
}

function stats({added, removed}) {
  return el("span", "stats", el("span", "add", "+" + added), " ", el("span", "del", "−" + removed));
}

function filters(host, choices, select) {
  const buttons = [];
  for (const [key, label] of Object.entries(choices)) {
    const button = el("button", "", bi(...label));
    button.setAttribute("aria-pressed", String(!buttons.length));
    button.onclick = () => {
      for (const b of buttons) b.setAttribute("aria-pressed", String(button === b));
      select(key);
    };
    host.append(button);
    buttons.push(button);
  }
}

function disclosure(zh, en, body) {
  return el("details", "", el("summary", "", bi(zh, en)), body);
}

function commitLabel(c) {
  return el("span", "track-row", badge(c.kind, kinds[c.kind]), el("b", "num", "#" + c.short_sha),
            badge(c.area, areas[c.area]), stats(c.stats));
}
