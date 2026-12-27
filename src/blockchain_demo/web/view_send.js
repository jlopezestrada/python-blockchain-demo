// Send coins, or try to break the rules and read what the node answers.

import { api } from "/api.js";
import { field, fill, h, number, select, verdict, whenChanged } from "/dom.js";
import { addressPicker, keepOptions, refusal, sentNotice } from "/forms.js";
import { isStaking, store, walletName, walletOptions } from "/store.js";
import { nameOf, playgroundHint, who } from "/words.js";

export function sendView(page) {
  if (!store.playground) {
    return { title: "Send coins", element: playgroundHint("send coins from this page") };
  }
  const form = createForm(page);
  const wallets = h("div");
  const drawWallets = whenChanged((list) => fill(wallets, walletList(list)));
  return {
    title: "Send coins",
    element: h(
      "div",
      null,
      h(
        "p",
        { class: "lead" },
        "A payment is a short text that says who pays whom, signed with the private key of the sender. The node checks it before it lets it wait for a block.",
      ),
      h("div", { class: "columns uneven" }, form.element, templates(form)),
      h("section", null, h("h2", null, "Wallets on this computer"), wallets, newWallet(page)),
    ),
    async refresh() {
      const { accounts } = await api.accounts();
      const balances = new Map(accounts.map((account) => [account.address, account]));
      form.refresh(balances);
      drawWallets(store.playground.wallets);
    },
  };
}

// --- Form --------------------------------------------------------------------------------------

function createForm(page) {
  const kind = select([
    ["transfer", "Pay somebody"],
    ["stake", "Lock coins as a stake"],
    ["unstake", "Take coins out of the stake"],
  ]);
  const sender = select(walletOptions());
  const recipient = addressPicker("To", {
    first: 1,
    hint: "It starts with B. Coins sent to an address without an owner are lost.",
  });
  const amount = h("input", { type: "number", min: "0", step: "1", value: "50", required: true });
  const fee = h("input", { type: "number", min: "0", step: "1", value: "1", required: true });
  const memo = h("input", { type: "text", maxlength: "140" });
  const sequence = h("input", { type: "number", min: "0", step: "1", placeholder: "automatic" });
  const funds = h("p", { class: "hint" });
  const result = h("div", { class: "result", "aria-live": "polite" });
  const submit = h("button", { type: "submit", class: "primary" }, "Sign and send");
  const memoField = field("Memo", memo, "Optional, and public for ever.");
  let accounts = new Map();

  function adapt() {
    const pays = kind.value === "transfer";
    recipient.element.hidden = !pays;
    memoField.hidden = !pays;
    const account = accounts.get(sender.value) ?? { balance: 0, stake: 0, sequence: 0 };
    const stake = account.stake > 0 ? ` and ${number(account.stake)} at stake` : "";
    funds.textContent = `${nameOf(sender.value)} has ${number(account.balance)} to spend${stake}.`;
  }
  for (const control of [kind, sender]) control.addEventListener("change", adapt);

  async function send() {
    const transaction = {
      wallet: walletName(sender.value),
      type: kind.value,
      amount: Number(amount.value),
      fee: Number(fee.value),
    };
    if (kind.value === "transfer") {
      transaction.recipient = recipient.value;
      if (memo.value) transaction.memo = memo.value;
    }
    if (sequence.value !== "") transaction.sequence = Number(sequence.value);
    submit.disabled = true;
    try {
      const { hash } = await api.send(transaction);
      fill(result, sentNotice(hash, page));
      sequence.value = "";
    } catch (error) {
      fill(
        result,
        refusal(
          error.message,
          "Nothing has happened to the ledger. Every other node would have refused it as well.",
        ),
      );
    }
    submit.disabled = false;
    await page.update();
  }

  const more = h(
    "details",
    null,
    h("summary", null, "Sequence number"),
    field(
      "Sequence number",
      sequence,
      "Counts the transactions of the sender. The node knows the next one, so leave it empty unless you want to break the rule.",
    ),
  );
  const element = h(
    "form",
    {
      on: {
        submit(event) {
          event.preventDefault();
          send();
        },
      },
    },
    isStaking() && field("What to do", kind),
    field("From", sender),
    funds,
    recipient.element,
    h("div", { class: "row" }, field("Amount", amount), field("Fee", fee)),
    memoField,
    more,
    submit,
    result,
  );
  adapt();

  return {
    element,
    refresh(latest) {
      accounts = latest;
      keepOptions(sender, walletOptions());
      recipient.refresh();
      adapt();
    },
    /** Fill in an example. The reader still has to press the button. */
    propose(values) {
      const account = accounts.get(sender.value) ?? { balance: 0, sequence: 0 };
      const { amount: coins, fee: price, memo: note = "", sequence: number = "" } = values(account);
      kind.value = "transfer";
      if (recipient.value === sender.value || !recipient.isWallet) {
        recipient.value = walletOptions().find(([key]) => key !== sender.value)[0];
      }
      amount.value = coins;
      fee.value = price;
      memo.value = note;
      sequence.value = number;
      more.open = number !== "";
      fill(result);
      adapt();
      submit.focus();
    },
  };
}

// --- Examples ----------------------------------------------------------------------------------

function templates(form) {
  const examples = [
    [
      "A plain payment",
      "Accepted. The sender signs, the fee goes to whoever makes the block.",
      () => ({ amount: 50, fee: 1, memo: "lunch" }),
    ],
    [
      "More than the sender has",
      "Refused. Every node knows the balance from the history.",
      ({ balance }) => ({ amount: balance + 1, fee: 0 }),
    ],
    [
      "The same sequence number again",
      "Refused. Otherwise anybody could send an old payment a second time and be paid twice.",
      ({ sequence }) => ({ amount: 10, fee: 1, sequence: Math.max(0, sequence - 1) }),
    ],
    [
      "A generous fee",
      "Accepted, and it overtakes the others that wait. Send a cheap one first and look at the chain page.",
      () => ({ amount: 5, fee: 20, memo: "urgent" }),
    ],
    [
      "Nothing at all",
      "Refused. A payment has to move at least one coin.",
      () => ({ amount: 0, fee: 1 }),
    ],
  ];
  return h(
    "aside",
    null,
    h("h2", null, "Things to try"),
    h("p", null, "Each one fills in the form. You press the button."),
    h(
      "ul",
      { class: "templates" },
      examples.map(([name, expectation, values]) =>
        h(
          "li",
          null,
          h(
            "button",
            { type: "button", class: "link", on: { click: () => form.propose(values) } },
            name,
          ),
          h("p", null, expectation),
        ),
      ),
    ),
  );
}

// --- Wallets -----------------------------------------------------------------------------------

function walletList(wallets) {
  return [
    h(
      "ul",
      { class: "sentences" },
      wallets.map(({ address }) => h("li", null, who(address))),
    ),
    h(
      "p",
      { class: "note" },
      "The keys of Alice, Bob and Charlie are made from their names, so they are the same on every computer and everybody knows them. Never use them for anything of value.",
    ),
  ];
}

function newWallet(page) {
  const name = h("input", { type: "text", maxlength: "32", required: true, autocomplete: "off" });
  const result = h("p", { "aria-live": "polite" });
  return h(
    "form",
    {
      on: {
        async submit(event) {
          event.preventDefault();
          try {
            const wallet = await api.createWallet(name.value.trim().toLowerCase());
            await page.update();
            name.value = "";
            fill(
              result,
              "Created ",
              who(wallet.address),
              ". Its random key lives in the memory of the program and is gone when it stops.",
            );
          } catch (error) {
            fill(result, verdict(false, error.message));
          }
        },
      },
    },
    h(
      "div",
      { class: "row" },
      field("Name of a new wallet", name),
      h("button", { type: "submit" }, "Create"),
    ),
    result,
  );
}
