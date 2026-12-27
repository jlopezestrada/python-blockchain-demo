// A short tour ("do this, look at that") and the words that one needs.

import { h } from "/dom.js";
import { isStaking, store } from "/store.js";

export function learnView(page, term) {
  const terms = new Map();
  const glossary = h(
    "dl",
    { class: "glossary" },
    GLOSSARY.map(([name, ...text]) => {
      const heading = h("dt", { tabindex: "-1" }, name);
      terms.set(name.toLowerCase().replaceAll(" ", "-"), heading);
      return [heading, h("dd", null, ...text)];
    }),
  );
  let arrived = false;
  return {
    title: "Learn",
    element: h(
      "div",
      null,
      h(
        "p",
        { class: "lead" },
        "A blockchain is a list of transactions that many computers keep in common, although none of them trusts the others. " +
          "It is tamper-evident, and expensive to rewrite. The tour shows where both come from.",
      ),
      h(
        "section",
        null,
        h("h2", null, "A short tour"),
        !store.playground &&
          h(
            "p",
            { class: "note" },
            "The tour needs the playground, which you get with ",
            h("code", null, "python main.py web"),
            ".",
          ),
        tour(),
      ),
      h("section", null, h("h2", null, "What this demonstration leaves out"), limits()),
      h("section", null, h("h2", null, "The words"), glossary),
    ),
    refresh() {
      if (arrived || !terms.has(term)) return;
      arrived = true;
      terms.get(term).scrollIntoView();
      terms.get(term).focus({ preventScroll: true });
    },
  };
}

// --- Tour --------------------------------------------------------------------------------------

function tour() {
  const steps = isStaking()
    ? [...FIRST_STEPS, STAKING_STEP, ...LAST_STEPS]
    : [...FIRST_STEPS, ...MINING_STEPS, ...LAST_STEPS];
  return h(
    "ol",
    { class: "tour" },
    steps.map(([name, path, action, observation]) =>
      h(
        "li",
        null,
        h("h3", null, h("a", { href: `#${path}` }, name)),
        h("p", null, h("b", null, "Do this. "), action),
        h("p", null, h("b", null, "Look at that. "), observation),
      ),
    ),
  );
}

const FIRST_STEPS = [
  [
    "Send a payment",
    "/send",
    "Let Alice pay Bob 50 coins, and go to the chain before the next block is made.",
    "The payment is under “Waiting for a block”, and the balances have not moved. Signing a payment is not enough: it counts when it is in a block.",
  ],
];

const MINING_STEPS = [
  [
    "Mine a block",
    "/",
    "Press “Mine a block” a few times.",
    "The number of attempts is different each time, sometimes ten times as many. It is a lottery. The hash of every block starts with zeros: that is the trace of the work, and anybody can check it with a single hash.",
  ],
  [
    "Be the miner yourself",
    "/block/1",
    "Go to “Be the miner” and change the nonce by one.",
    "The hash changes completely and is no longer below the target. No nonce is closer than another, so nobody can take a short cut.",
  ],
];

const STAKING_STEP = [
  "Wait for your turn",
  "/",
  "Look at the list of turns for half a minute.",
  "Whoever has more coins at stake wins more slots, but not always the next one. No computing power is spent: the seal of a block is the signature of its validator.",
];

const LAST_STEPS = [
  [
    "Try to spend what you do not have",
    "/send",
    "Choose “More than the sender has” and send it. Then try “The same sequence number again”.",
    "The node says exactly which rule is broken. It does not matter which node you ask, because they all know the whole history.",
  ],
  [
    "Rewrite history",
    "/tamper",
    "Falsify an old payment and go through the steps of the cover-up.",
    "Each repair breaks something else, until every later block has to be made again. The signature cannot be repaired at all without the private key.",
  ],
  [
    "Split the network",
    "/network",
    "Cut the line of node A, let both sides make blocks, and restore the line.",
    "One branch wins and the blocks of the other are dropped, with their rewards. That is why one waits for some confirmations before handing over the goods.",
  ],
  [
    "Use a contract",
    "/contracts",
    "Open the counter that is already on the chain, try “increment” and watch it step by step.",
    "Trying costs nothing and changes nothing. Only a transaction in a block changes the count, and every node then runs the same instructions.",
  ],
];

function limits() {
  return h(
    "ul",
    { class: "bullets" },
    [
      "The keys of Alice, Bob and Charlie are public. Whoever knows a private key owns the coins.",
      "Three nodes on one computer show how agreement works, not how safe it is. The safety of a real network comes from many independent participants.",
      "With little total work, anybody with a faster computer could rewrite this chain. That costs a fortune only when many others mine as well.",
      "Real Proof of Stake networks also punish validators who sign two competing blocks. This one does not.",
      "Names, exchange rates and refunds do not exist on a chain. A payment to the wrong address cannot be called back.",
    ].map((text) => h("li", null, text)),
  );
}

// --- Glossary ----------------------------------------------------------------------------------

const GLOSSARY = [
  [
    "Account",
    "An address with a balance. Nobody opens it: it exists as soon as it receives coins.",
  ],
  [
    "Address",
    "A short text that stands for an account, made by hashing its public key. The addresses of people start with B, those of contracts with C.",
  ],
  [
    "Block",
    "A batch of transactions with a header. The header stores the hash of the block before.",
  ],
  [
    "Block reward",
    "New coins for whoever makes a block. It is the only way in which coins come into being after the first block.",
  ],
  [
    "Confirmations",
    "How many blocks would have to be made again to undo a transaction, its own block included. More is safer.",
  ],
  ["Contract", "A program stored on the chain. All nodes run it and have to get the same result."],
  [
    "Difficulty",
    "The expected number of hashes until a block is found. 4 leading zeros in hexadecimal are 16⁴ = 65,536 expected hashes.",
  ],
  [
    "Double spend",
    "Paying two people with the same coins. Sequence numbers prevent it inside one chain, and agreeing on a single chain prevents it between branches.",
  ],
  [
    "Fee",
    "What the sender offers to whoever puts the transaction in a block. Space is limited, so higher fees go first.",
  ],
  [
    "Fork",
    "Two blocks at the same height. For a while the chain has two branches, until one gathers more work.",
  ],
  [
    "Gas",
    "The unit of work of contracts. The fee buys it in advance, so a program that never ends stops when it is used up.",
  ],
  [
    "Genesis block",
    "The first block, at height 0. It is not mined: it follows from the rules of the network.",
  ],
  [
    "Hash",
    "A fingerprint of data with a fixed length. The slightest change gives a completely different one, and nobody can find data for a given hash other than by trying. This page turns hashes into colours.",
  ],
  ["Height", "The position of a block, counted from 0."],
  ["Mempool", "The valid transactions that wait for a block. Every node has its own."],
  [
    "Merkle root",
    "One hash for a whole list, made by hashing in pairs. It allows short proofs that something is in the list.",
  ],
  ["Miner", "Somebody who looks for a nonce that makes the hash of a block small enough."],
  ["Node", "A computer with its own copy of the chain that checks everything itself."],
  ["Nonce", "The number that miners change until the hash fits. It has no other meaning."],
  [
    "Proof of Stake",
    "A way to choose who makes the next block: a draw among those who have locked coins.",
  ],
  [
    "Proof of Work",
    "A way to choose who makes the next block: whoever finds a small enough hash first. It makes rewriting history as expensive as writing it.",
  ],
  [
    "Reorganisation",
    "A node drops its latest blocks because another branch has more work. Their payments wait again, if they are still possible.",
  ],
  [
    "Sequence number",
    "How many transactions an account has sent before. Each number is used once, so a payment cannot be repeated by somebody else.",
  ],
  [
    "Signature",
    "Proof that the owner of a private key wrote exactly this text. Anybody can check it with the public key.",
  ],
  [
    "State root",
    "One hash for all balances and contracts after a block. With it, nodes notice at once when they do not agree.",
  ],
  ["Total work", "The sum of the difficulties of a branch. The branch with the most is the chain."],
  [
    "Validator",
    "Somebody who has locked coins and signs blocks when it is their turn, in Proof of Stake.",
  ],
  [
    "Wallet",
    "A private key and the software that signs with it. The coins are not in the wallet but in the ledger.",
  ],
];
