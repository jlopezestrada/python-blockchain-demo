// The chain: the figure that everything else refers to, and the buttons that make it grow.

import { api } from "/api.js";
import { drawPace } from "/chart.js";
import {
  button,
  duration,
  field,
  figure,
  fill,
  h,
  number,
  plural,
  select,
  verdict,
  whenChanged,
} from "/dom.js";
import { isStaking, store, walletName, walletOptions } from "/store.js";
import { createStrip } from "/strip.js";
import { chip, nameOf, playgroundHint, transactionItem, who } from "/words.js";

const FIRST_BLOCKS = 12;
const CHART_BLOCKS = 100;
const SHOWN_ACCOUNTS = 12;

export function chainView(page) {
  const strip = createStrip("Blocks of the chain, the newest on the right", { welcome: true });
  const older = button("Show earlier blocks", showOlder, { class: "link" });
  const balances = h("div");
  const pool = h("div");
  const chart = h("div");
  const controls = createControls(page);
  let start = null;
  let blocks = [];

  async function showOlder() {
    start = Math.max(0, blocks[0].header.height - FIRST_BLOCKS);
    try {
      await showBlocks();
      strip.reveal(0);
    } catch (error) {
      // The page says by itself that the connection is lost, and draws the figure when it is back.
      if (error.code !== "unreachable") throw error;
    }
  }

  async function showBlocks() {
    const { height } = store.status;
    start ??= Math.max(0, height + 1 - FIRST_BLOCKS);
    // When the figure would grow too long, the oldest blocks leave it again.
    start = Math.max(start, height + 1 - 100);
    ({ blocks } = await api.blocks(start, 100));
    strip.show(blocks);
    older.hidden = start === 0;
  }

  const drawBalances = whenChanged((accounts) => fill(balances, balanceTable(accounts)));
  const drawPool = whenChanged((transactions) => fill(pool, poolList(transactions)));

  return {
    title: "The chain",
    element: h(
      "div",
      null,
      h(
        "p",
        { class: "lead" },
        "Every block stores the hash of the block before it. Follow the colours: where two blocks touch, " +
          "the hash on one side and the previous hash on the other are the same, so their colours are the same.",
      ),
      figure(
        1,
        strip.element,
        "The newest block is on the right. Each colour is computed from a hash, so equal colours mean equal hashes. " +
          "Change one character in an old block and its hash changes, which cuts the ribbon. ",
        h("a", { href: "#/tamper" }, "Try that in the tamper lab"),
        ". ",
        older,
      ),
      controls.element,
      h(
        "div",
        { class: "columns" },
        h("section", null, h("h2", null, "Who has what"), balances),
        h("section", null, h("h2", null, "Waiting for a block"), pool),
      ),
      chart,
      h("section", null, h("h2", null, "Is everything in order?"), audit()),
    ),
    async refresh() {
      const [{ accounts }, { transactions }] = await Promise.all([
        api.accounts(),
        api.mempool(),
        showBlocks(),
      ]);
      drawBalances(accounts);
      drawPool(transactions);
      controls.refresh();
      if (store.status.retargeting) {
        const recent = (await api.latestBlocks(CHART_BLOCKS)).blocks;
        fill(chart, drawPace(recent, store.status.target_block_time));
      }
    },
    close: controls.close,
  };
}

function balanceTable(accounts) {
  const shown = accounts.slice(0, SHOWN_ACCOUNTS);
  const staking = isStaking();
  const most = Math.max(1, ...shown.map(({ balance, stake }) => balance + stake));
  return [
    h(
      "table",
      { class: "balances" },
      h(
        "thead",
        null,
        h(
          "tr",
          null,
          h("th", null, "Account"),
          h("th", { class: "figure" }, "Coins"),
          staking && h("th", { class: "figure" }, "Staked"),
        ),
      ),
      h(
        "tbody",
        null,
        shown.map(({ address, balance, stake }) => {
          const bar = h("span", { class: "bar", "aria-hidden": "true" });
          bar.style.width = `${(100 * (balance + stake)) / most}%`;
          return h(
            "tr",
            null,
            h("td", null, who(address), bar),
            h("td", { class: "figure" }, number(balance)),
            staking && h("td", { class: "figure" }, number(stake)),
          );
        }),
      ),
    ),
    accounts.length > shown.length &&
      h("p", { class: "muted" }, `and ${number(accounts.length - shown.length)} more accounts`),
    h(
      "p",
      { class: "note" },
      "No block says “Alice has this much”. Every node works it out by going through all the transactions.",
    ),
  ];
}

function poolList(transactions) {
  if (transactions.length === 0) {
    return h(
      "p",
      { class: "empty" },
      "Nothing is waiting. ",
      store.playground
        ? [
            h("a", { href: "#/send" }, "Send some coins"),
            " and the payment will appear here first.",
          ]
        : "New payments appear here first.",
    );
  }
  return [
    h("ol", { class: "sentences" }, transactions.slice(0, 20).map(transactionItem)),
    transactions.length > 20 &&
      h("p", { class: "muted" }, `and ${number(transactions.length - 20)} more`),
    h(
      "p",
      { class: "note" },
      "Signed and checked, but not final: they are in the order in which they enter a block, the highest fee first.",
    ),
  ];
}

function audit() {
  const result = h("div", { class: "below", "aria-live": "polite" });
  return h(
    "div",
    null,
    h(
      "p",
      null,
      "There is no administrator to ask. Any node can recompute every hash, check every signature and execute every " +
        "transaction again, from the first block to the last.",
    ),
    button("Check the whole chain", async () => {
      fill(result, h("p", null, await auditVerdict()));
    }),
    result,
  );
}

async function auditVerdict() {
  try {
    const { valid, blocks, seconds, issue_count: failures } = await api.validate();
    const checked = plural(blocks.length, "block");
    return valid
      ? verdict(true, `${checked} checked in ${duration(seconds)}. No rule is broken.`)
      : verdict(false, `${plural(failures, "check")} failed in ${checked}.`);
  } catch (error) {
    return verdict(false, error.message);
  }
}

// --- Controls ----------------------------------------------------------------------------------

function createControls(page) {
  if (!store.playground) {
    return {
      element: h("div", { class: "controls" }, playgroundHint("mine blocks and send coins")),
      refresh() {},
    };
  }
  return isStaking() ? stakingControls() : miningControls(page);
}

function miningControls(page) {
  const { production } = store.status;
  const miner = select(walletOptions(), production.miner ?? undefined);
  const result = h("p", { class: "result", "aria-live": "polite" });
  const automatic = h("input", { type: "checkbox", id: "automatic", checked: production.active });
  automatic.addEventListener("change", async () => {
    try {
      await api.produce({ active: automatic.checked });
    } catch (error) {
      automatic.checked = !automatic.checked;
      fill(result, verdict(false, error.message));
    }
    await page.update();
  });

  async function mine(count) {
    const stopWatching = watchSearch(result, store.status.height + 1);
    try {
      const { blocks } = await api.mine({ miner: walletName(miner.value), count });
      stopWatching();
      fill(result, ...describeSearch(blocks, store.status.difficulty));
    } catch (error) {
      stopWatching();
      fill(result, verdict(false, error.message));
    }
    await page.update();
  }

  return {
    element: h(
      "div",
      { class: "controls" },
      h(
        "div",
        { class: "row" },
        button("Mine a block", () => mine(1), { class: "primary" }),
        button("Mine 20 blocks", () => mine(20)),
        field("Reward goes to", miner),
        h("label", { class: "switch", for: "automatic" }, automatic, " Mine without stopping"),
      ),
      result,
    ),
    refresh() {
      if (document.activeElement !== automatic) automatic.checked = store.status.production.active;
    },
  };
}

function describeSearch(blocks, difficulty) {
  if (blocks.length === 0)
    return ["Another node found the block first, so the search was abandoned."];
  const attempts = blocks.reduce((total, block) => total + block.attempts, 0);
  const seconds = blocks.reduce((total, block) => total + block.seconds, 0);
  if (blocks.length > 1) {
    return [
      `${blocks.length} blocks found after ${number(attempts)} attempts in ${duration(seconds)}: ` +
        `${number(Math.round(attempts / blocks.length))} attempts for each, on average.`,
    ];
  }
  const [{ height, nonce, hash }] = blocks;
  return [
    `Block ${number(height)} found after ${plural(attempts, "attempt")} in ${duration(seconds)}. The nonce ${number(nonce)} gives `,
    chip(hash, { href: `#/block/${height}` }),
    `. ${number(difficulty)} attempts are needed on average, but it is pure luck.`,
  ];
}

/** Show how the search is going while the answer is still on its way. */
function watchSearch(output, height) {
  let running = true;
  const started = performance.now();
  (async () => {
    while (running) {
      await new Promise((resolve) => setTimeout(resolve, 400));
      if (!running) return;
      const { production } = await api.status().catch(() => ({ production: {} }));
      if (!running) return;
      const seconds = (performance.now() - started) / 1000;
      const progress =
        production.attempts > 0 ? `${number(production.attempts)} attempts so far` : "guessing";
      const speed =
        production.hash_rate > 0 ? `, ${number(Math.round(production.hash_rate))} per second` : "";
      output.textContent = `Looking for block ${number(production.height ?? height)}: ${progress}${speed} (${duration(seconds)}).`;
    }
  })();
  return () => {
    running = false;
  };
}

function stakingControls() {
  const turns = h("ol", { class: "turns" });
  function drawTurns() {
    const schedule = store.playground?.slot_schedule ?? [];
    fill(
      turns,
      schedule.map(({ slot, starts_at: startsAt, proposer }) => {
        const seconds = Math.ceil((startsAt - Date.now()) / 1000);
        const when = seconds > 0 ? `in ${seconds} s` : "now";
        return h(
          "li",
          { class: seconds > 0 ? null : "now" },
          h("span", { class: "muted" }, `slot ${slot}, ${when} `),
          nameOf(proposer),
        );
      }),
    );
  }
  const timer = setInterval(drawTurns, 1000);
  drawTurns();
  return {
    element: h(
      "section",
      { class: "controls" },
      h("h2", null, "Whose turn is it?"),
      turns,
      h(
        "p",
        { class: "note" },
        "Nobody mines here. Time is cut into slots and each slot has one winner, drawn at random with a chance " +
          "proportional to the coins at stake. All nodes compute the same winner, so nobody has to announce it. " +
          "The turns after the next block change when that block arrives.",
      ),
    ),
    refresh: drawTurns,
    close: () => clearInterval(timer),
  };
}
