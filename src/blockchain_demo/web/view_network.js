// The network: three nodes that agree, until somebody cuts the line between them.

import { api } from "/api.js";
import {
  button,
  clockTime,
  fill,
  figure,
  h,
  number,
  plural,
  s,
  verdict,
  whenChanged,
} from "/dom.js";
import { events, path, rememberBlocks } from "/history.js";
import { isStaking, store } from "/store.js";
import { chip, paint, playgroundHint, shortHash } from "/words.js";

const COLUMNS = 8;
const RECENT = 60;

export function networkView(page) {
  const lanes = h("div", { class: "lanes" });
  const summary = h("p", { "aria-live": "polite" });
  const tree = h("div");
  const log = h("div");
  const peers = h("div");
  const result = h("p", { class: "result", "aria-live": "polite" });

  async function act(work) {
    try {
      fill(result, await work());
    } catch (error) {
      fill(result, verdict(false, error.message));
    }
    await page.update();
  }

  const drawLanes = whenChanged(({ nodes }) => {
    const scroll = lanes.scrollLeft;
    const focus = document.activeElement?.dataset?.key;
    fill(lanes, nodeLanes(nodes, act));
    lanes.scrollLeft = scroll;
    if (focus) lanes.querySelector(`[data-key="${focus}"]`)?.focus();
    fill(summary, agreement(nodes));
  });
  const drawBranches = whenChanged(({ main, side }) => {
    fill(tree, branches(main, side));
    // The youngest branch is at the right end.
    const frame = tree.querySelector(".scroll");
    if (frame) frame.scrollLeft = frame.scrollWidth;
  });
  const drawLog = whenChanged((list) => fill(log, eventList(list)));
  const drawPeers = whenChanged((list) => fill(peers, peerTable(list)));

  return {
    title: "The network",
    element: h(
      "div",
      null,
      h(
        "p",
        { class: "lead" },
        "Every node keeps its own copy of the chain and believes nobody. When two copies differ, a node follows the ",
        isStaking() ? "longer one" : "one with more work behind it",
        ". That single rule brings everybody back together.",
      ),
      store.playground
        ? [
            figure(
              1,
              lanes,
              "The latest blocks of each node. The same colour in a column means the same block. ",
              summary,
            ),
            result,
            h(
              "div",
              { class: "columns" },
              experiment(),
              h("section", null, h("h2", null, "What has happened"), log),
            ),
          ]
        : [playgroundHint("watch three nodes and cut the line between them")],
      h("section", null, h("h2", null, "Branches"), tree),
      !store.playground && h("section", null, h("h2", null, "Peers"), peers),
    ),
    async refresh() {
      const [{ blocks: main }, { blocks: side }] = await Promise.all([
        api.latestBlocks(RECENT),
        api.forks(),
      ]);
      rememberBlocks([...main, ...side]);
      if (store.playground) {
        // The paths are part of what is drawn, so they decide whether it has changed.
        const nodes = store.playground.nodes.map((node) => ({
          ...node,
          path: [...path(node.tip_hash)],
        }));
        drawLanes({ nodes });
        drawLog(events);
      } else {
        drawPeers((await api.peers()).peers.map(({ last_seen: _, ...peer }) => peer));
      }
      drawBranches({ main: main.map(outline), side: side.map(outline) });
    },
  };
}

function outline({ hash, header, transactions }) {
  return {
    hash,
    height: header.height,
    previous: header.previous_hash,
    transactions: transactions.length,
  };
}

// --- Three rows of blocks ----------------------------------------------------------------------

function nodeLanes(nodes, act) {
  const top = Math.max(...nodes.map(({ height }) => height));
  const heights = Array.from({ length: COLUMNS }, (_, i) => top - COLUMNS + 1 + i).filter(
    (height) => height >= 0,
  );
  const paths = nodes.map((node) => new Map(node.path));
  const head = h(
    "tr",
    null,
    h("td"),
    heights.map((height) => {
      const differs = new Set(paths.map((blocks) => blocks.get(height)).filter(Boolean)).size > 1;
      return h(
        "th",
        { scope: "col", class: differs ? "differs" : null },
        number(height),
        differs &&
          h(
            "span",
            null,
            h("span", { "aria-hidden": "true" }, " ≠"),
            unseen(", not the same block"),
          ),
      );
    }),
    h("td"),
  );
  return h(
    "table",
    null,
    h("caption", { class: "unseen" }, "Latest blocks of each node by height"),
    h("thead", null, head),
    h(
      "tbody",
      null,
      nodes.map((node, row) =>
        h(
          "tr",
          { class: node.connected ? null : "cut" },
          h("th", { scope: "row" }, nodeLabel(node)),
          heights.map((height) => h("td", null, cell(height, paths[row].get(height), node))),
          h("td", { class: "actions" }, nodeButtons(node, act)),
        ),
      ),
    ),
  );
}

function nodeLabel({ name, height, connected, mempool_size: waiting, producing }) {
  return [
    h("b", null, `Node ${name}`),
    h(
      "small",
      null,
      `height ${number(height)}, `,
      connected ? "connected" : h("strong", null, "cut off"),
    ),
    waiting > 0 && h("small", null, `${plural(waiting, "transaction")} waiting`),
    producing && !isStaking() && h("small", null, "mining without stopping"),
  ];
}

/** Words for those who listen to the page instead of looking at it. */
function unseen(text) {
  return h("span", { class: "unseen" }, text);
}

function cell(height, hash, node) {
  if (height > node.height) return h("span", { class: "slot" });
  // Mined while nobody was looking.
  if (hash === undefined)
    return h(
      "span",
      { class: "slot unseen-block", title: "This page did not see this block" },
      "?",
    );
  return h(
    "span",
    { class: "slot filled", title: hash },
    paint(h("span", { class: "ribbon", "aria-hidden": "true" }), hash),
    h("code", null, hash.slice(-4)),
  );
}

function nodeButtons({ name, connected }, act) {
  return [
    !isStaking() &&
      button(
        "Mine here",
        () =>
          act(async () => {
            const { blocks } = await api.mine({ node: name, count: 1 });
            if (blocks.length === 0) return "Another node was faster.";
            return [
              `Node ${name} found block ${number(blocks[0].height)} after ${plural(blocks[0].attempts, "attempt")}: `,
              chip(blocks[0].hash),
            ];
          }),
        { "data-key": `mine-${name}`, "aria-label": `Mine a block on node ${name}` },
      ),
    button(
      connected ? "Cut the line" : "Restore the line",
      () =>
        act(async () => {
          await api.setNode(name, !connected);
          return connected
            ? `Node ${name} no longer hears the others, and they do not hear it. It goes on alone.`
            : `Node ${name} is back and compares its chain with those of the others.`;
        }),
      {
        "data-key": `line-${name}`,
        "aria-label": `${connected ? "Cut" : "Restore"} the line of node ${name}`,
      },
    ),
  ];
}

function agreement(nodes) {
  const tips = new Set(nodes.map((node) => node.tip_hash));
  if (tips.size === 1) return "At this moment all nodes agree.";
  const paths = nodes.map((node) => new Map(node.path));
  const lowest = Math.min(...nodes.map((node) => node.height));
  for (let height = 0; height <= lowest; height += 1) {
    const hashes = new Set(paths.map((blocks) => blocks.get(height)).filter(Boolean));
    if (hashes.size > 1)
      return h(
        "strong",
        null,
        `The nodes disagree from block ${number(height)} on: the chain has split.`,
      );
  }
  return "Some nodes are behind, but they do not contradict each other.";
}

function experiment() {
  const staking = isStaking();
  const steps = staking
    ? [
        "Cut the line of node A.",
        "Wait. Each side goes on only with its own validators, so blocks arrive more slowly and the colours part ways.",
        "Restore the line. The longer branch wins, and the other side drops its blocks.",
      ]
    : [
        ["Cut the line of node A."],
        [
          "Mine one block on A and two on B. C follows B, because they still hear each other. The colours part ways.",
        ],
        [
          "Restore the line of A. The branch of B has more work behind it, so A drops its own block and takes theirs.",
        ],
      ];
  return h(
    "section",
    null,
    h("h2", null, "Split the network"),
    h(
      "ol",
      { class: "steps plain" },
      steps.map((step) => h("li", null, step)),
    ),
    h(
      "p",
      { class: "note" },
      "Payments of a dropped block return to the queue, unless the winning branch has already spent the same coins. This is why shops wait for a few confirmations.",
    ),
  );
}

function eventList(list) {
  if (list.length === 0)
    return h("p", { class: "empty" }, "No node has had to change its mind yet.");
  return h(
    "ul",
    { class: "sentences" },
    list.map(({ name, dropped, time }) =>
      h(
        "li",
        null,
        h("time", { class: "muted" }, clockTime(time)),
        ` Node ${name} moved to a ${isStaking() ? "longer branch" : "branch with more work"} and dropped `,
        dropped.map(({ hash, height }, i) => [
          i > 0 && ", ",
          `block ${number(height)} `,
          chip(hash, { href: `#/block/${hash}` }),
        ]),
        ".",
      ),
    ),
  );
}

function peerTable(peers) {
  if (peers.length === 0)
    return h(
      "p",
      { class: "empty" },
      "This node has no peers. Start another one with --peer and its address.",
    );
  return h(
    "div",
    { class: "scroll", tabindex: "0", role: "region", "aria-label": "Peers" },
    h(
      "table",
      null,
      h(
        "thead",
        null,
        h(
          "tr",
          null,
          ["Node", "Address", "Height", "Tip", "Failures"].map((label) => h("th", null, label)),
        ),
      ),
      h(
        "tbody",
        null,
        peers.map(({ url, name, height, tip_hash: tip, failures }) =>
          h(
            "tr",
            null,
            h("td", null, name ?? "unknown"),
            h("td", null, h("code", null, url)),
            h("td", null, height === null ? "unknown" : number(height)),
            h("td", null, tip ? chip(tip) : ""),
            h("td", null, number(failures)),
          ),
        ),
      ),
    ),
  );
}

// --- Branches ----------------------------------------------------------------------------------

const STEP = 92;
const ROW = 58;
const BOX = { width: 68, height: 34 };

function branches(main, side) {
  const explanation =
    "A block that arrives on another branch is not wrong. This node keeps it, because that branch may still overtake the chain.";
  if (side.length === 0)
    return h(
      "p",
      { class: "empty" },
      `Node ${store.status.name} knows no other branch. `,
      explanation,
    );
  const top = main.at(-1).height;
  const last = Math.max(...side.map(({ height }) => height));
  const end = Math.min(top, last + 4);
  const start = Math.max(main[0].height, end - 11, 0);
  const shownSide = side.filter(({ height }) => height > start).sort((a, b) => a.height - b.height);
  const shownMain = main.filter(({ height }) => height >= start && height <= end);
  const places = new Map(shownMain.map((block) => [block.hash, { ...block, row: 0 }]));
  let rows = 0;
  for (const block of shownSide) {
    const parent = places.get(block.previous);
    // Continue the row of the parent, unless the parent is on the chain or has a child there already.
    const taken = [...places.values()].some(
      ({ row, height }) => row === parent?.row && height === block.height,
    );
    const row = parent && parent.row > 0 && !taken ? parent.row : (rows += 1);
    places.set(block.hash, { ...block, row });
  }
  const width = (end - start + 1) * STEP;
  const height = (rows + 1) * ROW + 22;
  const x = (block) => (block.height - start) * STEP + 2;
  const y = (block) => block.row * ROW + 22;
  const middle = BOX.height / 2;
  const drawing = s(
    "svg",
    {
      class: "tree",
      viewBox: `0 0 ${width} ${height}`,
      width,
      height,
      role: "group",
      "aria-label": "Tree of blocks",
    },
    shownMain.map((block) =>
      s(
        "text",
        { x: x(block) + BOX.width / 2, y: 12, "text-anchor": "middle" },
        String(block.height),
      ),
    ),
    [...places.values()].map((block) => {
      const parent = places.get(block.previous);
      if (!parent) return null;
      const from = x(parent) + BOX.width;
      return s("path", {
        class: "edge",
        d: `M${from} ${y(parent) + middle}h${(STEP - BOX.width) / 2}V${y(block) + middle}H${x(block)}`,
      });
    }),
    [...places.values()].map((block) =>
      s(
        "a",
        {
          href: `#/block/${block.hash}`,
          "aria-label": `Block ${block.height}, ${shortHash(block.hash)}${block.row > 0 ? ", not on the chain" : ""}`,
        },
        s("title", null, block.hash),
        s("rect", {
          class: block.row > 0 ? "box side" : "box",
          x: x(block),
          y: y(block),
          width: BOX.width,
          height: BOX.height,
          rx: 3,
        }),
        paint(
          s("rect", { class: "ink", x: x(block) + 6, y: y(block) + 9, width: 14, height: 11 }),
          block.hash,
        ),
        paint(
          s("rect", {
            class: "ink second",
            x: x(block) + 6,
            y: y(block) + 20,
            width: 14,
            height: 5,
          }),
          block.hash,
        ),
        s("text", { class: "digits", x: x(block) + 26, y: y(block) + 21 }, block.hash.slice(-4)),
      ),
    ),
  );
  return figure(
    store.playground ? 2 : 1,
    h(
      "div",
      { class: "scroll", tabindex: "0", role: "region", "aria-label": "Tree of blocks" },
      drawing,
    ),
    "The block tree of this node. The upper row is the chain, dashed blocks below it belong to branches that lost. ",
    explanation,
  );
}
