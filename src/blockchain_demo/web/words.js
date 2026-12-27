// How things of the chain are written: addresses with names, hashes with colours, transactions as
// sentences.

import { h, number, plural } from "/dom.js";

export const ZERO_HASH = "0".repeat(64);

// --- Hashes ------------------------------------------------------------------------------------

/** Give an element the two colours of a hash.
 *
 * Equal hashes get equal colours, so a link between two blocks can be seen without reading 64
 * digits. The colours come from the end of the hash, because Proof of Work makes the beginning of
 * all hashes alike. Hues near red are left out: red means that a check has failed.
 */
export function paint(element, hash) {
  if (hash === ZERO_HASH) {
    element.classList.add("blank");
    return element;
  }
  const hue = (from, to) => 50 + (parseInt(hash.slice(from, to), 16) / 0xffff) * 300;
  element.style.setProperty("--hue", hue(-4).toFixed(1));
  element.style.setProperty("--hue-2", hue(-8, -4).toFixed(1));
  // Lightness helps those who cannot tell the hues apart, and makes chance resemblances rare.
  element.style.setProperty("--shade", String(parseInt(hash.at(-9), 16) % 3));
  element.style.setProperty("--shade-2", String(parseInt(hash.at(-10), 16) % 3));
  return element;
}

export function shortHash(hash) {
  return `${hash.slice(0, 8)}…${hash.slice(-4)}`;
}

/** Write a hash with its leading zeros set apart: they are the visible trace of the work. */
export function hashText(hash, full = false) {
  const text = full ? hash : shortHash(hash);
  const zeros = hash === ZERO_HASH ? 0 : /^0*/.exec(text)[0].length;
  return h(
    "code",
    { class: full ? "hash full" : "hash", title: full ? null : hash },
    zeros > 0 && h("span", { class: "zeros" }, text.slice(0, zeros)),
    text.slice(zeros),
  );
}

/** The colour chip of a hash, followed by its digits. */
export function chip(hash, { full = false, href } = {}) {
  const swatch = paint(h("span", { class: "swatch", "aria-hidden": "true" }), hash);
  const content = [swatch, hashText(hash, full)];
  return href ? h("a", { class: "chip", href }, content) : h("span", { class: "chip" }, content);
}

// --- Addresses ---------------------------------------------------------------------------------

const names = new Map();

/** Remember the names of the wallets and contracts. They exist only on this computer. */
export function rememberNames(wallets, contracts) {
  names.clear();
  for (const { address, name } of contracts) names.set(address, name);
  for (const { address, name } of wallets) names.set(address, capitalise(name));
}

export function capitalise(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function shortAddress(address) {
  if (address.length < 14) return address;
  // The invisible characters around the dots keep a line from ending there.
  return `${address.slice(0, 6)}\u2060…\u2060${address.slice(-5)}`;
}

/** The shortest way to call somebody, for use inside sentences. */
export function nameOf(address) {
  if (!address) return "nobody";
  return names.get(address) ?? shortAddress(address);
}

/** A name with its address, linked to the page of the account or contract. */
export function who(address) {
  if (!address) return h("span", { class: "muted" }, "nobody");
  const name = names.get(address);
  const short = h("code", { title: address }, shortAddress(address));
  const href = address.startsWith("C") ? `#/contracts/${address}` : `#/account/${address}`;
  return h(
    "a",
    { class: "who", href },
    name ? [`${name} `, h("small", null, "(", short, ")")] : short,
  );
}

// --- Transactions ------------------------------------------------------------------------------

export function coins(amount) {
  return plural(amount, "coin");
}

/** Say in one sentence what a transaction does. */
export function describe(transaction) {
  const { type, recipient, amount, data } = transaction;
  const sender = nameOf(transaction.sender);
  switch (type) {
    case "coinbase":
      return `Reward of ${number(amount)} for ${nameOf(recipient)}`;
    case "transfer":
      return `${sender} paid ${nameOf(recipient)} ${number(amount)}`;
    case "deploy":
      return `${sender} deployed the contract ${data.name}`;
    case "call": {
      const method = typeof data.args[0] === "string" ? data.args[0] : "the code";
      const extra = amount > 0 ? ` with ${coins(amount)}` : "";
      return `${sender} called ${method} of ${nameOf(recipient)}${extra}`;
    }
    case "stake":
      return `${sender} staked ${number(amount)}`;
    case "unstake":
      return `${sender} withdrew ${number(amount)} from the stake`;
    default:
      return `${sender}: ${type}`;
  }
}

/** A transaction as a list item: a sentence that links to its page. */
export function transactionItem({ hash, transaction, receipt }) {
  return h(
    "li",
    null,
    h("a", { href: `#/transaction/${hash}` }, describe(transaction)),
    transaction.fee > 0 && h("span", { class: "muted" }, ` fee ${number(transaction.fee)}`),
    receipt && !receipt.success && h("span", { class: "muted" }, " (failed, the fee was charged)"),
  );
}

export function difficultyText({ consensus, difficulty, leading_zeros: zeros }) {
  if (consensus === "pos") return "Proof of Stake: validators take turns";
  // Once the difficulty has been adjusted it is no longer a whole number of zeros.
  if (difficulty === 16 ** zeros) {
    return `${plural(zeros, "leading zero")} = ${plural(difficulty, "expected hash", "expected hashes")}`;
  }
  return `difficulty ${number(difficulty)}: that many expected hashes per block`;
}

/** What is said instead of the controls when the node is not part of a playground. */
export function playgroundHint(what) {
  return h(
    "p",
    { class: "note" },
    `This page is connected to a single node, which only answers questions. To ${what}, start the playground with `,
    h("code", null, "python main.py web"),
    ".",
  );
}

// --- Checks ------------------------------------------------------------------------------------

const CHECKS = {
  bad_genesis: "first block",
  broken_link: "link to the block before",
  bad_height: "height",
  bad_timestamp: "time",
  too_early: "time",
  bad_difficulty: "difficulty",
  bad_proof: "proof of work",
  bad_seal: "seal",
  bad_proposer: "proposer",
  bad_merkle_root: "Merkle root",
  bad_coinbase: "block reward",
  bad_transaction: "signature or fields",
  bad_state: "execution",
  bad_state_root: "state root",
  unknown_state: "balances",
  too_large: "size",
  malformed: "format",
};

/** The name of a check of validation.py in plain words. */
export function checkName({ code, message }) {
  if (code === "bad_transaction" && message.includes("signature")) return "signature";
  return CHECKS[code] ?? code;
}

/** The checks of a block that really failed.
 *
 * After an invalid block the balances are unknown, so the blocks that follow cannot be judged. That
 * is a consequence and not one more broken rule.
 */
export function failedChecks({ issues }) {
  return issues.filter(({ code }) => code !== "unknown_state");
}
