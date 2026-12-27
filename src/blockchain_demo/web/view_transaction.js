// One transaction: what was signed, by whom, what came of it, and the proof that it is in its block.

import { api } from "/api.js";
import { button, fill, fullTime, h, number, plural, verdict, whenChanged } from "/dom.js";
import { innerNode, leafNode, transactionHash } from "/hash.js";
import { addressOf, verifySignature } from "/signature.js";
import { chip, coins, describe, who } from "/words.js";

export function transactionView(page, hash) {
  const element = h("div");
  const place = h("div", { "aria-live": "polite" });
  const heading = document.createTextNode("Transaction");
  const draw = whenChanged(({ found, proof }) => {
    heading.data = describe(found.transaction);
    fill(element, place, content(found, proof));
  });
  return {
    title: "Transaction",
    heading,
    element,
    async refresh() {
      const { confirmations, ...found } = await api.transaction(hash);
      const proof = found.status === "confirmed" ? await api.proof(hash) : null;
      draw({ found, proof });
      fill(place, whereabouts(found, confirmations));
    },
  };
}

function whereabouts(found, confirmations) {
  if (found.status === "pending") {
    return h(
      "p",
      null,
      "Waiting for a block. The signature is valid and the sender has the coins, but until a block contains it nothing has happened.",
    );
  }
  return h(
    "p",
    null,
    "In ",
    h("a", { href: `#/block/${found.block_hash}` }, `block ${number(found.height)}`),
    `, position ${found.position}, with ${plural(confirmations, "confirmation")}: `,
    confirmations === 1
      ? "one block would have to be made again to undo it."
      : `${number(confirmations)} blocks would have to be made again to undo it.`,
  );
}

function content({ hash, transaction, receipt }, proof) {
  return [
    h("p", { class: "identity" }, "Hash ", chip(hash, { full: true })),
    factsTable(transaction),
    h("section", null, h("h2", null, "The signature"), signature(transaction)),
    receipt && h("section", null, h("h2", null, "What came of it"), outcome(receipt)),
    proof && h("section", null, h("h2", null, "Proof that it is in the block"), proofSteps(proof)),
    h(
      "section",
      null,
      h("h2", null, "What was hashed"),
      h(
        "p",
        null,
        "The hash of the transaction covers every character of this text, the signature included. " +
          "To hash it, the fields are sorted and written without spaces. ",
        check(transactionHash(transaction) === hash),
      ),
      h("pre", null, layOut(transaction)),
    ),
  ];
}

/** Write JSON over several lines, but the instructions of a contract in one line each. */
function layOut(value) {
  return JSON.stringify(value, null, 2).replace(/\[\n\s+([^[\]]*?)\n\s+\]/g, (_, items) => {
    return `[${items.replace(/\n\s+/g, " ")}]`;
  });
}

function check(good) {
  return good
    ? verdict(true, "Recomputed here: the hash is right")
    : verdict(false, "Recomputed here: the hash is wrong");
}

function factsTable({ type, sender, recipient, amount, fee, sequence, timestamp, data }) {
  const rows = [
    sender && ["From", who(sender)],
    recipient && [type === "call" ? "Contract" : "To", who(recipient)],
    amount > 0 && ["Amount", coins(amount)],
    sender && [
      "Fee",
      [coins(fee), h("span", { class: "muted" }, ", for whoever puts it in a block")],
    ],
    sender && [
      "Sequence number",
      [
        number(sequence),
        h(
          "span",
          { class: "muted" },
          `: ${sequence === 0 ? "the first transaction" : `${plural(sequence, "transaction")} came before`} from this account, and it can be used only once`,
        ),
      ],
    ],
    type === "call" && [
      "Arguments",
      h("code", null, data.args.map((arg) => JSON.stringify(arg)).join(", ")),
    ],
    data.memo && ["Memo", `“${data.memo}”`],
    ["Written", fullTime(timestamp)],
  ].filter(Boolean);
  return h(
    "dl",
    { class: "facts-list" },
    rows.map(([term, value]) => [h("dt", null, term), h("dd", null, value)]),
  );
}

// --- Signature ---------------------------------------------------------------------------------

function signature(transaction) {
  if (transaction.type === "coinbase") {
    return h(
      "p",
      null,
      "A block reward has no sender, so nobody signs it. The rules fix its amount to the last coin, so there is nothing to agree with either.",
    );
  }
  const mine = addressOf(transaction.public_key) === transaction.sender;
  const experiment = h("div", { class: "result", "aria-live": "polite" });
  return [
    h(
      "p",
      null,
      "Only somebody who knows the private key of the sender could have written this signature, and anybody can check it with the public key. " +
        "Your browser has just done that:",
    ),
    h(
      "ul",
      { class: "verdicts" },
      h(
        "li",
        null,
        verdict(
          mine,
          mine
            ? "The public key belongs to the address of the sender"
            : "The public key is not the one of the sender",
        ),
      ),
      h(
        "li",
        null,
        verifySignature(transaction)
          ? verdict(true, "The signature matches every field")
          : verdict(false, "The signature does not match"),
      ),
    ),
    h(
      "p",
      null,
      "The signature covers the whole text. What happens when somebody changes it on the way?",
    ),
    button(
      transaction.type === "transfer"
        ? "Add 1 coin to the amount and check again"
        : "Add 1 coin to the fee and check again",
      () => {
        const key = transaction.type === "transfer" ? "amount" : "fee";
        const changed = { ...transaction, [key]: transaction[key] + 1 };
        const good = verifySignature(changed);
        fill(
          experiment,
          h(
            "p",
            null,
            verdict(
              good,
              good
                ? "The signature matches"
                : `With ${key} ${number(changed[key])} the signature does not match. A new one takes the private key.`,
            ),
          ),
        );
      },
    ),
    experiment,
  ];
}

// --- Receipt -----------------------------------------------------------------------------------

function outcome(receipt) {
  const rows = [
    receipt.gas_used > 0 && [
      "Gas used",
      [number(receipt.gas_used), h("span", { class: "muted" }, ", the work it caused")],
    ],
    receipt.return_value !== null && ["Returned", value(receipt.return_value)],
    receipt.contract && ["Contract", who(receipt.contract)],
    ...receipt.events.map((event) => [
      "Event",
      [h("code", null, event.name), " ", value(event.value)],
    ]),
  ].filter(Boolean);
  return [
    h(
      "p",
      null,
      receipt.success
        ? verdict(true, "Carried out")
        : [
            verdict(false, `Failed: ${receipt.error}`),
            h("br"),
            "All its effects were undone. The fee was still charged, because every node did the work.",
          ],
    ),
    rows.length > 0 &&
      h(
        "dl",
        { class: "facts-list" },
        rows.map(([term, content]) => [h("dt", null, term), h("dd", null, content)]),
      ),
  ];
}

function value(content) {
  const isAddress =
    typeof content === "string" && /^[BC][1-9A-HJ-NP-Za-km-z]{32,33}$/.test(content);
  return isAddress ? who(content) : h("code", null, JSON.stringify(content));
}

// --- Merkle proof ------------------------------------------------------------------------------

function proofSteps({ transaction_hash: hash, header, steps }) {
  let node = leafNode(hash);
  const total = steps.length;
  const lines = [
    h(
      "li",
      null,
      h("p", null, "Hash the transaction hash, with a 0 in front that marks a leaf."),
      h("p", { class: "sum" }, chip(hash), " gives ", chip(node)),
    ),
  ];
  for (const { side, hash: sibling } of steps) {
    const result = side === "left" ? innerNode(sibling, node) : innerNode(node, sibling);
    const pair =
      side === "left" ? [chip(sibling), " and ", chip(node)] : [chip(node), " and ", chip(sibling)];
    lines.push(
      h(
        "li",
        null,
        h("p", null, `Hash it together with its neighbour on the ${side}.`),
        h("p", { class: "sum" }, ...pair, " give ", chip(result)),
      ),
    );
    node = result;
  }
  const good = node === header.merkle_root;
  return [
    h(
      "p",
      null,
      total === 0
        ? "It is the only transaction of its block, so no other hash is needed."
        : `To be convinced one needs ${plural(total, "hash", "hashes")} and the header of the block, and not the other transactions. That is how a phone can check a payment.`,
    ),
    h(
      "ol",
      { class: "steps" },
      lines,
      h(
        "li",
        null,
        h("p", null, "Compare the result with the Merkle root in the header of the block."),
        h("p", { class: "sum" }, chip(node), " and ", chip(header.merkle_root)),
        h(
          "p",
          null,
          verdict(
            good,
            good
              ? "They are equal: the transaction is in the block"
              : "They differ: the proof is worthless",
          ),
        ),
      ),
    ),
  ];
}
