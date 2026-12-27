// Parts of forms that several views share.

import { api } from "/api.js";
import { button, field, fill, h, icon, number, select, verdict } from "/dom.js";
import { isStaking, walletOptions } from "/store.js";
import { chip } from "/words.js";

const OTHER = "other";

/** Ask for an address: one of the wallets, or any other one. */
export function addressPicker(label, { first = 0, hint } = {}) {
  const options = () => [...walletOptions(), [OTHER, "Another address"]];
  const choice = select(options(), walletOptions()[first]?.[0]);
  const text = h("input", { type: "text", spellcheck: "false", autocomplete: "off" });
  const written = field("Address", text, hint);
  const adapt = () => {
    written.hidden = choice.value !== OTHER;
  };
  choice.addEventListener("change", adapt);
  adapt();
  return {
    element: h("div", { class: "group" }, field(label, choice), written),
    get value() {
      return choice.value === OTHER ? text.value.trim() : choice.value;
    },
    set value(address) {
      choice.value = address;
      adapt();
    },
    get isWallet() {
      return choice.value !== OTHER;
    },
    refresh: () => keepOptions(choice, options()),
  };
}

/** Give a select new options without losing the choice. */
export function keepOptions(element, options) {
  if (element.options.length === options.length) return;
  const { value } = element;
  fill(
    element,
    options.map(([key, label]) => h("option", { value: key }, label)),
  );
  element.value = value;
}

/** Say that a transaction is on its way, offer to put it into a block, and follow it there. */
export function sentNotice(hash, page) {
  const waiting = h("span", null, " It waits for a block.");
  const next = isStaking()
    ? h("p", null, "The next validator will include it in a few seconds.")
    : button("Mine a block now", mine);
  const outcome = h("p", { "aria-live": "polite" });
  let settled = false;

  function settle(...parts) {
    settled = true;
    waiting.remove();
    next.remove();
    fill(outcome, ...parts);
  }

  async function look() {
    const { height, receipt } = await api.transaction(hash);
    if (settled || height === null) return;
    const block = h("a", { href: `#/block/${height}` }, `block ${number(height)}`);
    if (receipt.success) settle(verdict(true, "It is in ", block, " now"), ".");
    else
      settle(
        verdict(false, "It is in ", block, ` and failed: ${receipt.error}. The fee was charged`),
        ".",
      );
  }

  async function follow() {
    if (settled || !outcome.isConnected) return;
    try {
      await look();
    } catch (error) {
      if (error.code === "not_found")
        settle(
          verdict(false, "The node has dropped it"),
          ". When the next block was made, the transaction could not be executed.",
        );
    }
    setTimeout(follow, 1000);
  }

  async function mine() {
    try {
      await api.mine({ count: 1 });
      await look();
    } catch (error) {
      fill(outcome, verdict(false, error.message));
    }
    await page.update();
  }

  setTimeout(follow, 1000);
  return [
    h(
      "p",
      null,
      verdict(true, "Accepted by the node"),
      " as ",
      chip(hash, { href: `#/transaction/${hash}` }),
      ".",
      waiting,
    ),
    next,
    outcome,
  ];
}

/** Show why the node said no, in its own words. */
export function refusal(message, ...more) {
  return h(
    "div",
    { class: "problem" },
    icon("cross"),
    h(
      "div",
      null,
      h("p", null, h("strong", null, "The node refuses it: "), message),
      more.length > 0 && h("p", null, ...more),
    ),
  );
}
