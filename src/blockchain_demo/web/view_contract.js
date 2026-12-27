// One contract: its methods as forms, its memory, its events and its code.

import { api } from "/api.js";
import { createSource, createTrace, showValue } from "/code.js";
import { button, field, fill, h, number, select, verdict, whenChanged } from "/dom.js";
import { addressPicker, keepOptions, refusal, sentNotice } from "/forms.js";
import { store, walletName, walletOptions } from "/store.js";
import { coins, nameOf, playgroundHint, who } from "/words.js";

const GAS_PER_FEE = 100;

export function contractView(page, address) {
  const element = h("div");
  const facts = h("p", { class: "facts" });
  const storage = h("div");
  const events = h("div");
  let caller = null;
  const drawStorage = whenChanged((content) => fill(storage, storageTable(content)));
  const drawEvents = whenChanged((list) => fill(events, eventList(list)));
  return {
    title: nameOf(address),
    element,
    async refresh() {
      const contract = await api.contract(address);
      if (!element.hasChildNodes()) {
        caller = select(walletOptions());
        fill(element, facts, layout(contract, caller, page, storage, events));
      }
      if (caller) keepOptions(caller, walletOptions());
      fill(
        facts,
        "Deployed by ",
        who(contract.creator),
        `, holds ${coins(contract.balance)}. Address `,
        h("code", { class: "hash full" }, address),
      );
      drawStorage(contract.storage);
      drawEvents(contract.events);
    },
  };
}

function layout(contract, caller, page, storage, events) {
  const source = createSource(contract.source);
  const methods = contract.methods ?? [];
  const ask = createCaller(contract, caller, source, page);
  const views = methods.filter((method) => method.view);
  const actions = methods.filter((method) => !method.view);
  return h(
    "div",
    { class: "columns uneven code-right" },
    h(
      "div",
      null,
      store.playground && h("div", { class: "row" }, field("Call it as", caller)),
      actions.length > 0 &&
        h(
          "section",
          null,
          h("h2", null, "Change something"),
          h(
            "p",
            null,
            "These methods change the memory of the contract, so they need a transaction in a block. Try them first: that costs nothing.",
          ),
          actions.map((method) => methodForm(method, ask)),
        ),
      views.length > 0 &&
        h(
          "section",
          null,
          h("h2", null, "Ask something"),
          h("p", null, "Reading is free. Only this node does the work, and nothing is written."),
          views.map((method) => methodForm(method, ask)),
        ),
      methods.length === 0 && h("section", null, h("h2", null, "Call it"), freeForm(ask)),
      !store.playground && playgroundHint("send transactions to it"),
    ),
    h(
      "div",
      null,
      h("section", null, h("h2", null, "What it remembers"), storage),
      h("section", null, h("h2", null, "Events"), events),
      h(
        "section",
        { class: "follow" },
        h("h2", null, "Its code"),
        sourceNote(contract),
        source.element,
      ),
    ),
  );
}

function sourceNote({ example, instructions }) {
  const count = Array.isArray(instructions) ? instructions.length : instructions;
  return h(
    "p",
    null,
    example
      ? `The chain stores only the ${number(count)} instructions. They are identical to those of this example, so here is its original source with comments.`
      : `The chain stores ${number(count)} instructions, without names or comments. This is their translation back into source code.`,
  );
}

// --- Calls -------------------------------------------------------------------------------------

function createCaller(contract, caller, source, page) {
  return {
    /** Run the code on this node only and show what would happen. */
    async rehearse(args, amount, output) {
      try {
        const call = { args, amount, trace: true };
        if (caller.value) call.caller = caller.value;
        const { trace, ...result } = await api.dryRun(contract.address, call);
        fill(output, rehearsal(result, trace, source));
      } catch (error) {
        fill(output, refusal(error.message));
      }
    },
    async send(args, amount, fee, output) {
      try {
        const sent = await api.send({
          wallet: walletName(caller.value),
          type: "call",
          contract: contract.address,
          args,
          amount,
          fee,
        });
        fill(output, sentNotice(sent.hash, page));
      } catch (error) {
        fill(output, refusal(error.message));
      }
      await page.update();
    },
  };
}

function rehearsal({ success, return_value: value, gas_used: gas, error, events }, trace, source) {
  const fee = Math.max(1, Math.ceil(gas / GAS_PER_FEE));
  return [
    h(
      "p",
      null,
      success
        ? verdict(
            true,
            value === null
              ? "It works, and returns nothing"
              : ["It returns ", h("code", null, showValue(value))],
          )
        : verdict(false, `It fails: ${error}`),
      h("span", { class: "muted" }, ` (${number(gas)} gas, so a fee of at least ${number(fee)})`),
    ),
    events.length > 0 &&
      h(
        "p",
        null,
        "Events: ",
        events.map((event, i) => [
          i > 0 && ", ",
          event.name,
          " ",
          h("code", null, showValue(event.value)),
        ]),
      ),
    trace?.length > 0 && replay(trace, source),
  ];
}

function replay(trace, source) {
  const details = h("details", null, h("summary", null, "Watch it step by step"));
  details.addEventListener("toggle", () => {
    if (!details.open) source.mark(null);
    else if (details.children.length === 1) details.append(createTrace(trace, source));
  });
  return details;
}

function methodForm(method, ask) {
  const inputs = method.params.map(parameterInput);
  const amount = h("input", { type: "number", min: "0", step: "1", value: "10" });
  const fee = h("input", { type: "number", min: "1", step: "1", value: "10" });
  const output = h("div", { class: "result", "aria-live": "polite" });
  const args = () => [method.name, ...inputs.map((input) => input.read())];
  const coinsSent = () => (method.payable ? Number(amount.value) : 0);
  const run = method.view ? "Ask" : "Try it";
  const named = { "aria-label": `${run}: ${method.name}` };
  return h(
    "div",
    // A question without parameters needs no more than a line.
    { class: method.view && inputs.length === 0 ? "method brief" : "method" },
    h("div", null, h("h3", null, h("code", null, method.name)), h("p", null, method.description)),
    h(
      "div",
      { class: "row" },
      inputs.map((input) => input.element),
      method.payable && field("Coins to send", amount),
      !method.view && store.playground && field("Fee", fee),
      button(run, () => ask.rehearse(args(), coinsSent(), output), named),
      !method.view &&
        store.playground &&
        button("Send", () => ask.send(args(), coinsSent(), Number(fee.value), output), {
          class: "primary",
          "aria-label": `Send: ${method.name}`,
        }),
    ),
    output,
  );
}

function parameterInput({ name, type }) {
  const label = name.replaceAll("_", " ");
  if (type === "address") {
    const picker = addressPicker(label);
    return { element: picker.element, read: () => picker.value };
  }
  const input =
    type === "integer"
      ? h("input", { type: "number", min: "0", step: "1", value: "1" })
      : h("input", { type: "text", maxlength: "256" });
  return {
    element: field(label, input),
    read: () => (type === "integer" ? Number(input.value) : input.value),
  };
}

/** For contracts whose methods nobody has described. */
function freeForm(ask) {
  const args = h("input", { type: "text", value: "", spellcheck: "false", autocomplete: "off" });
  const amount = h("input", { type: "number", min: "0", step: "1", value: "0" });
  const fee = h("input", { type: "number", min: "1", step: "1", value: "10" });
  const output = h("div", { class: "result", "aria-live": "polite" });
  // "5, hello" stands for the number 5 and the text "hello".
  const read = () =>
    args.value
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean)
      .map((part) => (/^\d+$/.test(part) ? Number(part) : part.replace(/^"(.*)"$/, "$1")));
  return [
    h(
      "p",
      null,
      "The chain does not know what this contract calls its methods. Read its code to see what it does with its arguments.",
    ),
    h(
      "div",
      { class: "row" },
      field("Arguments, separated by commas", args),
      field("Coins to send", amount),
      store.playground && field("Fee", fee),
      button("Try it", () => ask.rehearse(read(), Number(amount.value), output)),
      store.playground &&
        button("Send", () => ask.send(read(), Number(amount.value), Number(fee.value), output), {
          class: "primary",
        }),
    ),
    output,
  ];
}

// --- Memory and events -------------------------------------------------------------------------

function storageTable(storage) {
  const entries = Object.entries(storage);
  if (entries.length === 0)
    return h("p", { class: "empty" }, "Nothing yet. A contract starts with an empty memory.");
  return h(
    "div",
    { class: "scroll", tabindex: "0", role: "region", "aria-label": "Memory of the contract" },
    h(
      "table",
      null,
      h("thead", null, h("tr", null, h("th", null, "Key"), h("th", null, "Value"))),
      h(
        "tbody",
        null,
        entries.map(([key, value]) =>
          h(
            "tr",
            null,
            h("td", null, h("code", null, readableKey(key))),
            h("td", null, h("code", null, showValue(value))),
          ),
        ),
      ),
    ),
  );
}

/** Keys such as "balance:B..." contain an address. Show whose it is. */
function readableKey(key) {
  return key.replace(/[BC][1-9A-HJ-NP-Za-km-z]{32,33}/g, (address) => nameOf(address));
}

function eventList(events) {
  if (events.length === 0)
    return h(
      "p",
      { class: "empty" },
      "None yet. A contract uses events to tell applications what has happened.",
    );
  return h(
    "ul",
    { class: "sentences" },
    events.map(({ height, transaction, name, value }) =>
      h(
        "li",
        null,
        h("a", { href: `#/transaction/${transaction}` }, `Block ${number(height)}`),
        ` ${name} `,
        h("code", null, showValue(value)),
      ),
    ),
  );
}
