function splitLines(text) {
  if (!text) return [];
  const lines = text.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/);
  if (lines.at(-1) === "") lines.pop();
  return lines;
}

// Hirschberg LCS: keep only a row of lengths, never a quadratic table.
function matches(a, b) {
  const pairs = [];
  function lengths(i, end, j, width, step) {
    const row = new Uint32Array(width + 1);
    for (; i !== end; i += step) {
      let diagonal = 0;
      for (let k = 1; k <= width; k++) {
        const prev = row[k];
        row[k] = a[i] === b[j + (k - 1) * step] ? diagonal + 1 : Math.max(prev, row[k - 1]);
        diagonal = prev;
      }
    }
    return row;
  }
  function split(i, mid, x, j, y) {
    const left = lengths(i, mid, j, y - j, 1);
    const right = lengths(x - 1, mid - 1, y - 1, y - j, -1);
    let best = 0;
    for (let k = 1; k <= y - j; k++) {
      if (left[k] + right[y - j - k] > left[best] + right[y - j - best]) best = k;
    }
    return j + best;
  }
  function visit(i, x, j, y) {
    while (i < x && j < y && a[i] === b[j]) pairs.push([i++, j++]);
    const end = x;
    while (i < x && j < y && a[x - 1] === b[y - 1]) { x--; y--; }
    if (i < x && j < y) {
      if (x - i === 1) {
        for (; j < y; j++) {
          if (a[i] === b[j]) { pairs.push([i, j]); break; }
        }
      } else {
        const mid = (i + x) >> 1, k = split(i, mid, x, j, y);
        visit(i, mid, j, k);
        visit(mid, x, k, y);
      }
    }
    while (x < end) pairs.push([x++, y++]);
  }
  visit(0, a.length, 0, b.length);
  return pairs;
}

function compareLines(before, after) {
  const a = splitLines(before), b = splitLines(after);
  const lines = [];
  let i = 0, j = 0;
  const pairs = matches(a, b);
  for (const [x, y] of [...pairs, [a.length, b.length]]) {
    while (i < x) lines.push({type: "del", text: a[i], old_no: ++i, new_no: null});
    while (j < y) lines.push({type: "add", text: b[j], old_no: null, new_no: ++j});
    if (i < a.length) lines.push({type: "ctx", text: a[i], old_no: ++i, new_no: ++j});
  }
  return {lines, added: b.length - pairs.length, removed: a.length - pairs.length};
}

// Expand the server's alignment rather than recomputing it for duplicate lines.
function expandDiff(before, hunks) {
  const a = splitLines(before), result = [];
  let i = 0, j = 0;
  function context(end) {
    while (i < end) result.push({type: "ctx", text: a[i], old_no: ++i, new_no: ++j});
  }
  for (const hunk of hunks) {
    const [, start, length] = /^@@ -(\d+),(\d+)/.exec(hunk.header);
    context(Number(start) - (Number(length) ? 1 : 0));
    for (const line of hunk.lines) {
      result.push(line);
      if (line.old_no !== null) i++;
      if (line.new_no !== null) j++;
    }
  }
  context(a.length);
  return result;
}

function groupDiff(lines, full) {
  const ranges = [];
  if (full && lines.length) ranges.push([0, lines.length]);
  else lines.forEach((line, k) => {
    if (line.type === "ctx") return;
    const start = Math.max(k - 3, 0), end = Math.min(k + 4, lines.length);
    const last = ranges.at(-1);
    if (last && last[1] >= start) last[1] = end;
    else ranges.push([start, end]);
  });
  return ranges.map(([start, end]) => {
    const part = lines.slice(start, end);
    function range(field) {
      const side = part.filter(line => line[field] !== null);
      return side.length ? `${side[0][field]},${side.length}` : "0,0";
    }
    return {header: `@@ -${range("old_no")} +${range("new_no")} @@`, lines: part};
  });
}
