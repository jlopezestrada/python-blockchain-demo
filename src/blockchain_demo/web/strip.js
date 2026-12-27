// The central figure: blocks in a row, joined by their hashes.
//
// The lower edge of each block is a ribbon with two halves, like a domino. The left half has the
// colour of the previous hash that the block stores, the right half that of its own hash. Two
// neighbours belong together when the ribbon runs on across the gap in one colour.

import { clockTime, h, icon, number, verdict } from "/dom.js";
import { ZERO_HASH, checkName, describe, failedChecks, hashText, paint } from "/words.js";

const MAX_LINES = 4;

/** Create an empty strip. `show(blocks, reports)` fills it and may be called again and again. */
export function createStrip(label, { welcome = false } = {}) {
  const list = h("ol", { class: "strip" });
  const element = h(
    "div",
    { class: "strip-frame", tabindex: "0", role: "region", "aria-label": label },
    list,
  );
  let shown = [];

  /** Draw the blocks, and next to each what its audit says when `reports` is given. */
  function show(blocks, reports = []) {
    const keys = blocks.map(({ hash }, i) =>
      JSON.stringify([hash, blocks[i + 1]?.header.previous_hash, blocks[i - 1]?.hash, reports[i]]),
    );
    const atEnd = element.scrollLeft + element.clientWidth >= element.scrollWidth - 40;
    // Only what is new is drawn, so that reading or tabbing through old blocks is not disturbed.
    let same = 0;
    while (same < keys.length && keys[same] === shown[same]) same += 1;
    while (list.children.length > same) list.lastChild.remove();
    blocks.slice(same).forEach((block, i) => {
      const card = drawBlock(block, blocks[same + i - 1], blocks[same + i + 1], reports[same + i]);
      if (welcome && shown.length > 0 && !shown.some((key) => key.includes(block.hash)))
        card.classList.add("fresh");
      list.append(card);
    });
    shown = keys;
    if (atEnd) element.scrollLeft = element.scrollWidth;
  }

  /** Scroll until a block is in the middle. */
  function reveal(position) {
    const card = list.children[position];
    if (!card) return;
    element.scrollLeft = card.offsetLeft - (element.clientWidth - card.offsetWidth) / 2;
  }

  return { element, show, reveal };
}

function drawBlock(block, before, after, report) {
  const { header, transactions, hash } = block;
  const failures = report ? failedChecks(report) : [];
  const unknown = report !== undefined && failures.length < report.issues.length;
  const broken = before !== undefined && before.hash !== header.previous_hash;
  return h(
    "li",
    { class: failures.length > 0 ? "block failed" : unknown ? "block unknown" : "block" },
    broken &&
      h(
        "span",
        { class: "break" },
        icon("cross"),
        h("span", { class: "unseen" }, "The link is broken"),
      ),
    h(
      "div",
      { class: "block-body" },
      h(
        "div",
        { class: "block-head" },
        h("h3", null, title(block, report)),
        h(
          "time",
          { datetime: new Date(header.timestamp).toISOString() },
          clockTime(header.timestamp),
        ),
      ),
      drawTransactions(header, transactions),
      report && drawIssues(failures, unknown),
      h("p", { class: "nonce" }, seal(header)),
    ),
    h(
      "div",
      { class: "links" },
      drawEnd(
        "previous",
        "previous hash",
        header.previous_hash,
        before !== undefined || header.height > 0,
      ),
      drawEnd("own", "hash", hash, after !== undefined),
    ),
  );
}

function title({ header }, report) {
  const text = header.height === 0 ? "Block 0, genesis" : `Block ${number(header.height)}`;
  // A forged block exists only in the tamper lab, so there is no page to link to.
  return report ? text : h("a", { href: `#/block/${header.height}` }, text);
}

function seal(header) {
  if (header.height === 0) return "agreed in advance, not mined";
  return header.signature ? "signed by its validator" : `nonce ${number(header.nonce)}`;
}

function drawTransactions(header, transactions) {
  if (transactions.length === 0)
    return h("p", { class: "entries" }, "The rules and the first coins.");
  // The reward is the same in every block, so it goes last.
  const [reward, ...others] = transactions;
  const lines = others.slice(0, others.length > MAX_LINES ? MAX_LINES - 1 : MAX_LINES);
  const hidden = others.length - lines.length;
  return h(
    "ul",
    { class: "entries" },
    lines.map(({ transaction }) => h("li", null, describe(transaction))),
    hidden > 0 && h("li", { class: "muted" }, `and ${number(hidden)} more`),
    h("li", { class: "muted" }, describe(reward.transaction)),
  );
}

function drawIssues(failures, unknown) {
  if (failures.length === 0) {
    return unknown
      ? h("p", { class: "issues" }, "Cannot be judged: it builds on a block that is not valid.")
      : verdict(true, "All checks pass");
  }
  return h(
    "div",
    { class: "issues" },
    verdict(false, failures.length === 1 ? "1 check fails" : `${failures.length} checks fail`),
    h(
      "ul",
      null,
      failures.map((issue) => h("li", { title: issue.message }, checkName(issue))),
    ),
  );
}

function drawEnd(kind, label, hash, joined) {
  const ribbon = paint(
    h("span", { class: joined ? "ribbon joined" : "ribbon", "aria-hidden": "true" }),
    hash,
  );
  return h(
    "div",
    { class: `end ${kind}` },
    ribbon,
    h("span", { class: "label" }, label),
    hash === ZERO_HASH ? h("span", { class: "muted" }, "none") : hashText(hash),
  );
}
