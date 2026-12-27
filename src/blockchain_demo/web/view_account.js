// One account: its coins and everything it was part of.

import { api } from "/api.js";
import { fill, h, number, whenChanged } from "/dom.js";
import { store } from "/store.js";
import { coins, nameOf, transactionItem } from "/words.js";

export function accountView(page, address) {
  const element = h("div");
  const draw = whenChanged(({ account, wallet }) => fill(element, content(account, wallet)));
  return {
    title: nameOf(address),
    element,
    async refresh() {
      const account = await api.account(address);
      const wallet = store.playground?.wallets.find((item) => item.address === address) ?? null;
      draw({ account, wallet });
    },
  };
}

function content(account, wallet) {
  const history = account.history;
  return [
    h("p", { class: "identity" }, "Address ", h("code", { class: "hash full" }, account.address)),
    wallet &&
      h(
        "p",
        null,
        "The name is known only to this computer. The chain stores addresses, and an address is a hash of a public key.",
      ),
    h(
      "dl",
      { class: "facts-list" },
      h("dt", null, "Coins"),
      h("dd", null, number(account.balance)),
      account.stake > 0 && [
        h("dt", null, "Staked"),
        h(
          "dd",
          null,
          coins(account.stake),
          h("span", { class: "muted" }, ", locked to take part in the draw for the next block"),
        ),
      ],
      h("dt", null, "Next sequence number"),
      h(
        "dd",
        null,
        number(account.next_sequence),
        h("span", { class: "muted" }, ", which the next transaction from here must carry"),
      ),
    ),
    h(
      "section",
      null,
      h("h2", null, "History"),
      history.length === 0
        ? h("p", { class: "empty" }, "This account has not been part of any transaction yet.")
        : h("ul", { class: "sentences" }, history.map(transactionItem)),
    ),
  ];
}
