// One block: what each field is for, how its hash is made, and the tree over its transactions.

import { api } from "/api.js";
import {
  button,
  field,
  figure,
  fill,
  fullTime,
  h,
  number,
  plural,
  verdict,
  whenChanged,
} from "/dom.js";
import { blockHash, meetsDifficulty, nonceHex, sealHash, sealText, target } from "/hash.js";
import { drawMerkleTree } from "/merkle_figure.js";
import { isStaking, store } from "/store.js";
import { ZERO_HASH, chip, hashText, transactionItem, who } from "/words.js";

export function blockView(page, id) {
  const element = h("div");
  const place = h("p", { class: "facts", "aria-live": "polite" });
  const title = document.createTextNode(/^\d+$/.test(id) ? `Block ${number(Number(id))}` : "Block");
  const draw = whenChanged((block) => {
    title.data =
      block.header.height === 0
        ? "Block 0, the genesis block"
        : `Block ${number(block.header.height)}`;
    fill(element, place, content(block));
  });
  return {
    title: "Block",
    heading: title,
    element,
    async refresh() {
      const { on_chain: onChain, confirmations, ...block } = await api.block(id);
      draw(block);
      const next = onChain && block.header.height < store.status.height;
      fill(
        place,
        onChain
          ? `Part of the chain, with ${plural(confirmations, "confirmation")}. `
          : "Not part of the chain: this node follows another branch. ",
        block.header.height > 0 &&
          h("a", { href: `#/block/${block.header.previous_hash}` }, "Previous block"),
        next && [
          block.header.height > 0 && " · ",
          h("a", { href: `#/block/${block.header.height + 1}` }, "Next block"),
        ],
      );
    },
  };
}

function content(block) {
  const { header, transactions, hash } = block;
  const tree = transactions.length > 0 ? drawMerkleTree(transactions) : null;
  return [
    h("p", { class: "identity" }, "Hash ", chip(hash, { full: true })),
    header.height === 0 &&
      h(
        "p",
        { class: "lead" },
        "Nobody mined this block. It follows from the rules of the network, which are hashed into its message: with other rules " +
          "this block would have another hash, and so would every block after it.",
      ),
    h("section", null, h("h2", null, "The header"), headerIntro(), headerTable(header)),
    h("section", null, h("h2", null, "How the hash is made"), recipe(header, hash)),
    tree &&
      h(
        "section",
        null,
        h("h2", null, "The transactions"),
        h(
          "p",
          null,
          "The header stores only one hash for all of them, the Merkle root. Neighbours are hashed in pairs, level by level, until one hash is left.",
        ),
        figure(
          1,
          tree.element,
          "The Merkle tree of this block, computed in your browser. ",
          tree.root === header.merkle_root
            ? verdict(true, "Its root is the one in the header.")
            : verdict(false, "Its root is not the one in the header."),
        ),
        transactionList(transactions, tree),
      ),
  ];
}

function transactionList(transactions, tree) {
  const list = h("ol", { class: "sentences", start: "0" }, transactions.map(transactionItem));
  [...list.children].forEach((item, leaf) => {
    item.addEventListener("pointerenter", () => tree.highlight(leaf));
    item.addEventListener("pointerleave", () => tree.highlight(null));
    item.addEventListener("focusin", () => tree.highlight(leaf));
    item.addEventListener("focusout", () => tree.highlight(null));
  });
  return list;
}

// --- Header ------------------------------------------------------------------------------------

function headerIntro() {
  return h(
    "p",
    null,
    "The header is the only part of a block that is hashed directly. It is small, and yet nothing in the block can change " +
      "without changing it.",
  );
}

function headerTable(header) {
  const empty = h("span", { class: "muted" }, "empty");
  const text = (value) =>
    value === "" ? empty.cloneNode(true) : h("code", { class: "hash full" }, value);
  const rows = [
    ["height", number(header.height), "Its position. The first block has height 0."],
    [
      "previous_hash",
      header.previous_hash === ZERO_HASH
        ? h("span", null, "64 zeros")
        : chip(header.previous_hash, { full: true, href: `#/block/${header.previous_hash}` }),
      "The link that makes it a chain. It fixes the block before, which fixes the one before that, and so on to the first.",
    ],
    [
      "timestamp",
      fullTime(header.timestamp),
      "When it was made. It must be later than the block before, and it is used to measure the pace.",
    ],
    [
      "merkle_root",
      chip(header.merkle_root, { full: true }),
      "One hash for all the transactions. Change a memo and it no longer fits.",
    ],
    [
      "state_root",
      chip(header.state_root, { full: true }),
      "One hash for all the balances and contracts after this block, so that nodes notice if they disagree.",
    ],
    [
      "difficulty",
      plural(header.difficulty, "expected hash", "expected hashes"),
      isStaking()
        ? "Always 1: with Proof of Stake no work is needed."
        : "How much work the block must show. It is part of the hash, so a miner cannot make it easier afterwards.",
    ],
    ["proposer", who(header.proposer), "Who made the block, and receives the reward and the fees."],
    [
      "message",
      text(header.message),
      "A short free text. In the first block it is the hash of the rules of the network.",
    ],
    [
      "nonce",
      number(header.nonce),
      isStaking()
        ? "Always 0: there is nothing to guess with Proof of Stake."
        : "The number that miners look for. It has no meaning, it only makes the hash come out small enough.",
    ],
    ["public_key", text(header.public_key), "The key of the validator. Empty with Proof of Work."],
    [
      "signature",
      text(header.signature),
      "The signature of the validator. Empty with Proof of Work, where the work itself is the seal.",
    ],
  ];
  return h(
    "table",
    { class: "fields" },
    h(
      "thead",
      null,
      h(
        "tr",
        null,
        h("th", null, "Field"),
        h("th", null, "Value"),
        h("th", null, "Why it is there"),
      ),
    ),
    h(
      "tbody",
      null,
      rows.map(([name, value, why]) =>
        h(
          "tr",
          null,
          h("th", { scope: "row" }, h("code", null, name)),
          h("td", null, value),
          h("td", { class: "why" }, why),
        ),
      ),
    ),
  );
}

// --- The hash, step by step --------------------------------------------------------------------

function recipe(header, hash) {
  const seal = sealHash(header);
  const result = blockHash(seal, header.nonce, header.signature);
  const signed = header.signature !== "";
  return [
    h(
      "p",
      null,
      "These steps were just carried out by your browser, with the values of this block.",
    ),
    h(
      "div",
      { class: "columns recipe" },
      h(
        "ol",
        { class: "steps" },
        h(
          "li",
          null,
          h(
            "p",
            null,
            "Write down every field except the nonce and the signature, always in the same order and without spaces.",
          ),
          h("pre", null, sealText(header)),
        ),
        h(
          "li",
          null,
          h(
            "p",
            null,
            "Hash that text with SHA-256. This is the seal hash, which a miner computes only once.",
          ),
          h("p", null, hashText(seal, true)),
        ),
        h(
          "li",
          null,
          h(
            "p",
            null,
            signed
              ? "Append the nonce as 8 bytes, and the signature."
              : "Append the nonce as 8 bytes.",
          ),
          h(
            "p",
            null,
            `${number(header.nonce)} = `,
            h("code", { class: "hash full" }, nonceHex(header.nonce)),
            signed && h("code", { class: "hash full" }, ` ${header.signature}`),
          ),
        ),
        h(
          "li",
          null,
          h("p", null, "Hash the result. This is the hash of the block."),
          h("p", null, chip(result, { full: true })),
          h(
            "p",
            null,
            verdict(
              result === hash,
              result === hash ? "The same as the node says" : "Not what the node says",
            ),
          ),
        ),
        header.height > 0 && !signed && comparison(header, result),
      ),
      header.height > 0 && !signed && guessing(header, seal),
    ),
  ];
}

function comparison(header, hash) {
  return h(
    "li",
    null,
    h(
      "p",
      null,
      `Compare it with the target, 2²⁵⁶ divided by the difficulty. A hash is a random number, so it is small enough once in ${number(header.difficulty)} attempts.`,
    ),
    h(
      "div",
      { class: "scroll", tabindex: "0", role: "region", "aria-label": "Hash and target" },
      h(
        "dl",
        { class: "compare" },
        h("dt", null, "hash"),
        h("dd", null, hashText(hash, true)),
        h("dt", null, "target"),
        h("dd", null, hashText(target(header.difficulty), true)),
      ),
    ),
    h(
      "p",
      null,
      meetsDifficulty(hash, header.difficulty)
        ? verdict(true, "The hash is below the target, so the block is valid")
        : verdict(false, "The hash is above the target"),
    ),
  );
}

/** Let the reader change the nonce and see how the hash jumps around. */
function guessing(header, seal) {
  const input = h("input", { type: "number", min: "0", step: "1", value: String(header.nonce) });
  const output = h("div", { class: "guess", "aria-live": "polite" });
  function show() {
    const nonce = Number(input.value);
    if (!Number.isSafeInteger(nonce) || nonce < 0) {
      fill(output, h("p", null, "A nonce is a whole number, 0 or more."));
      return;
    }
    const hash = blockHash(seal, nonce, "");
    const good = meetsDifficulty(hash, header.difficulty);
    fill(
      output,
      h("p", null, chip(hash, { full: true })),
      h(
        "p",
        null,
        good
          ? verdict(true, "Below the target: this one seals the block")
          : "Above the target: not valid, try another one",
      ),
    );
  }
  const move = (step) => () => {
    input.value = String(Math.max(0, Number(input.value) + step));
    show();
  };
  input.addEventListener("input", show);
  show();
  return h(
    "div",
    { class: "aside" },
    h("h3", null, "Be the miner"),
    h(
      "p",
      null,
      "Change the nonce by one and the hash is a completely different number. There is no “almost”, so there is nothing better than trying.",
    ),
    h(
      "div",
      { class: "row" },
      field("Nonce", input),
      button("One less", move(-1)),
      button("One more", move(1)),
    ),
    output,
  );
}
