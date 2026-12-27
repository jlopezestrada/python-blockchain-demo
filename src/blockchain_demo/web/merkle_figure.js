// The Merkle tree of a block. Pointing at a transaction shows which hashes prove that it is there.

import { h, number, plural, s } from "/dom.js";
import { merkleTree } from "/hash.js";
import { describe, paint } from "/words.js";

const LEAF_GAP = 104;
const NODE_WIDTH = 88;
const NODE_HEIGHT = 30;
const LEVEL_GAP = 68;
const MARGIN = 10;

/** Draw the tree over some transactions ({hash, transaction}). */
export function drawMerkleTree(transactions) {
  const root = merkleTree(transactions.map(({ hash }) => hash));
  const leaves = transactions.length;
  const width = leaves * LEAF_GAP + 2 * MARGIN - (LEAF_GAP - NODE_WIDTH);
  const height = root.level * LEVEL_GAP + NODE_HEIGHT + 54;
  const edges = s("g", { class: "edges" });
  const nodes = s("g");
  const parts = new Map();
  const caption = h("p", { class: "readout", "aria-live": "polite" });

  function place(node) {
    // Children first: a parent stands in the middle above them.
    const children = node.left ? [node.left, node.right] : [];
    const places = children.map(place);
    const x =
      places.length > 0
        ? (places[0] + places[1]) / 2
        : MARGIN + node.leaf * LEAF_GAP + NODE_WIDTH / 2;
    const y = MARGIN + (root.level - node.level) * LEVEL_GAP;
    children.forEach((child, i) => {
      const childTop = MARGIN + (root.level - child.level) * LEVEL_GAP;
      // Sideways first: the column above a node that skips levels is always free.
      const bend = y + (LEVEL_GAP + NODE_HEIGHT) / 2;
      const edge = s("path", { d: `M${x} ${y + NODE_HEIGHT}V${bend}H${places[i]}V${childTop}` });
      edges.append(edge);
      parts.set(child, { ...parts.get(child), edge, parent: node, sibling: children[1 - i] });
    });
    const box = drawNode(node.hash, x, y);
    parts.set(node, { ...parts.get(node), box });
    nodes.append(box);
    return x;
  }
  place(root);

  const byLeaf = [];
  for (const node of parts.keys()) if (node.leaf !== undefined) byLeaf[node.leaf] = node;

  function highlight(leaf) {
    for (const { box, edge } of parts.values()) {
      box.classList.remove("path", "proof");
      edge?.classList.remove("path");
    }
    if (leaf === null || leaves < 2) {
      caption.textContent =
        leaves < 2
          ? "With a single transaction the tree is only a leaf, and the leaf is the root."
          : "Point at a transaction, or move to it with the Tab key, to see its path to the root.";
      return;
    }
    let proof = 0;
    for (let node = byLeaf[leaf]; node; node = parts.get(node).parent) {
      const { box, edge, sibling } = parts.get(node);
      box.classList.add("path");
      edge?.classList.add("path");
      if (sibling) {
        parts.get(sibling).box.classList.add("proof");
        proof += 1;
      }
    }
    caption.textContent =
      `“${describe(transactions[leaf].transaction)}”: ${plural(proof, "neighbour")} (dashed) ` +
      `${proof === 1 ? "is" : "are"} enough to work out the root and prove that it is in the block, ` +
      `without the other ${plural(leaves - 1, "transaction")}.`;
  }

  const labels = transactions.map(({ hash }, leaf) => {
    const x = MARGIN + leaf * LEAF_GAP + NODE_WIDTH / 2;
    const y = MARGIN + root.level * LEVEL_GAP + NODE_HEIGHT;
    return s(
      "a",
      {
        href: `#/transaction/${hash}`,
        "aria-label": describe(transactions[leaf].transaction),
        on: {
          pointerenter: () => highlight(leaf),
          pointerleave: () => highlight(null),
          focus: () => highlight(leaf),
          blur: () => highlight(null),
        },
      },
      s("rect", {
        class: "hit",
        x: x - NODE_WIDTH / 2,
        y: y - NODE_HEIGHT,
        width: NODE_WIDTH,
        height: NODE_HEIGHT + 34,
      }),
      s(
        "text",
        { x, y: y + 20, "text-anchor": "middle" },
        leaf === 0 ? "reward" : `transaction ${number(leaf)}`,
      ),
    );
  });
  highlight(null);

  const drawing = s(
    "svg",
    {
      class: "merkle",
      viewBox: `0 0 ${width} ${height}`,
      width,
      height,
      role: "group",
      "aria-label": "Merkle tree",
    },
    edges,
    nodes,
    labels,
  );
  return {
    root: root.hash,
    highlight,
    element: h(
      "div",
      null,
      h(
        "div",
        {
          class: "scroll",
          tabindex: "0",
          role: "region",
          "aria-label": "Merkle tree of the block",
        },
        drawing,
      ),
      caption,
    ),
  };
}

function drawNode(hash, x, y) {
  const left = x - NODE_WIDTH / 2;
  return s(
    "g",
    { class: "node" },
    s("title", null, hash),
    s("rect", { class: "box", x: left, y, width: NODE_WIDTH, height: NODE_HEIGHT, rx: 3 }),
    paint(s("rect", { class: "ink", x: left + 6, y: y + 8, width: 14, height: 10 }), hash),
    paint(s("rect", { class: "ink second", x: left + 6, y: y + 18, width: 14, height: 4 }), hash),
    s("text", { class: "digits", x: left + 26, y: y + 20 }, hash.slice(0, 7)),
  );
}
