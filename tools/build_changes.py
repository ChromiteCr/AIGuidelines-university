#!/usr/bin/env python3
"""Build the site-wide observations log and school status matrix."""

from build_schools import Balance, DOCS, TPL, with_tracking
from sitelib import wrap_document


def main():
    template = TPL.with_name("changes.template.html").read_text(encoding="utf-8")
    school = TPL.read_text(encoding="utf-8")
    shared = school.split("/* shared:start */")[1].split("/* shared:end */")[0]
    page = with_tracking(template.replace("/*__SHARED_CSS__*/", shared), "changes.js")
    check = Balance()
    check.feed(page)
    check.close()
    if check.errors or check.stack:
        raise SystemExit(f"changes.html: {check.errors[:3]} {check.stack[-3:]}")
    (DOCS / "changes.html").write_text(wrap_document(page), encoding="utf-8")
    print("动态规则追踪 → docs/changes.html")


if __name__ == "__main__":
    main()
