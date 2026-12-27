// The tamper lab: rewrite an old payment and watch the cover-up fall behind.

import { api } from "/api.js";
import {
  button,
  duration,
  field,
  figure,
  fill,
  h,
  number,
  plural,
  select,
  whenChanged,
} from "/dom.js";
import { refusal } from "/forms.js";
import { isStaking, store, walletOptions } from "/store.js";
import { createStrip } from "/strip.js";
import { chip, describe, failedChecks, playgroundHint } from "/words.js";

const MAX_BLOCKS = 100;

export function tamperView() {
  const lead = h(
    "p",
    { class: "lead" },
    "The chain is only data on somebody’s disk, so it can be edited. What matters is that the others notice. " +
      "Play the attacker: change an old payment, then try to hide it, one repair at a time.",
  );
  if (!store.playground) {
    return { title: "Tamper lab", element: h("div", null, lead, playgroundHint("forge a chain")) };
  }
  const setup = h("div");
  const stage = h("div");
  const drawSetup = whenChanged((blocks) => fill(setup, createSetup(blocks, stage)));
  return {
    title: "Tamper lab",
    element: h(
      "div",
      null,
      lead,
      h(
        "p",
        { class: "note" },
        "You work on a copy. The real chain and the three nodes are not touched.",
      ),
      setup,
      stage,
    ),
    async refresh() {
      // A forgery that is on the table must not change under the hands of the reader.
      if (stage.hasChildNodes()) return;
      drawSetup(
        (await api.latestBlocks(MAX_BLOCKS)).blocks.map(({ confirmations: _, ...block }) => block),
      );
    },
  };
}

function createSetup(blocks, stage) {
  const payments = blocks.flatMap(({ header, transactions }) =>
    transactions
      .map(({ transaction }, position) => ({ height: header.height, position, transaction }))
      .filter(({ transaction }) => transaction.type === "transfer"),
  );
  if (payments.length === 0) {
    return h(
      "p",
      { class: "empty" },
      "There is no payment to falsify yet. ",
      h("a", { href: "#/send" }, "Send some coins"),
      ", mine a block, and come back.",
    );
  }
  const target = select(
    payments.map(({ height, transaction }, i) => [
      String(i),
      `Block ${height}: ${describe(transaction)}`,
    ]),
  );
  const payment = field("Payment", target);
  payment.classList.add("wide");
  const amount = h("input", { type: "number", min: "1", step: "1", required: true });
  const recipient = select([]);
  const problem = h("div", { "aria-live": "polite" });
  const submit = h("button", { type: "submit", class: "primary" }, "Falsify it");

  function adapt() {
    const { transaction } = payments[Number(target.value)];
    amount.value = String(
      transaction.amount >= 10 ? Math.floor(transaction.amount / 10) : transaction.amount + 100,
    );
    const others = walletOptions().filter(([address]) => address !== transaction.recipient);
    fill(
      recipient,
      [["", "unchanged"], ...others].map(([key, label]) => h("option", { value: key }, label)),
    );
  }
  target.addEventListener("change", adapt);
  adapt();

  const form = h(
    "form",
    {
      class: "row",
      on: {
        async submit(event) {
          event.preventDefault();
          const { height, position, transaction } = payments[Number(target.value)];
          const edit = { height, position };
          if (Number(amount.value) !== transaction.amount) edit.amount = Number(amount.value);
          if (recipient.value) edit.recipient = recipient.value;
          submit.disabled = true;
          fill(problem);
          const started = performance.now();
          try {
            const forgery = await api.tamper(edit);
            const seconds = (performance.now() - started) / 1000;
            form.hidden = true;
            fill(
              stage,
              createStage(forgery, height, seconds, () => {
                form.hidden = false;
                fill(stage);
                target.focus();
              }),
            );
            stage.querySelector("h2").focus();
          } catch (error) {
            fill(problem, refusal(error.message));
          }
          submit.disabled = false;
        },
      },
    },
    payment,
    field("New amount", amount),
    field("New recipient", recipient),
    submit,
  );
  return h("div", null, form, problem);
}

function createStage({ original, steps }, height, seconds, reset) {
  const strip = createStrip("The forged chain");
  const heading = h("h2", { tabindex: "-1" });
  const explanation = h("p");
  const changes = h("div");
  const messages = h("div");
  const trail = h("ol", { class: "trail" });
  const buttons = h("div", { class: "row" });
  let current = 0;
  let reached = 0;

  function show(index) {
    current = index;
    reached = Math.max(reached, index);
    const { title, explanation: text, blocks, report } = steps[index];
    heading.textContent = `Step ${index + 1} of ${steps.length}: ${title}`;
    explanation.textContent = text;
    strip.show(blocks, report.blocks);
    fill(changes, changeTable(original[height], blocks[height]));
    fill(messages, messageList(report));
    fill(
      trail,
      steps.slice(0, reached + 1).map((step, i) =>
        h(
          "li",
          null,
          h(
            "button",
            {
              type: "button",
              class: "link",
              "aria-current": i === index ? "step" : null,
              on: { click: () => show(i) },
            },
            step.title,
          ),
          h("div", { class: "muted" }, summary(step.report)),
        ),
      ),
    );
    const next = steps[index + 1];
    fill(
      buttons,
      next &&
        button(
          `Next: ${next.title[0].toLowerCase()}${next.title.slice(1)}`,
          () => {
            show(index + 1);
            heading.focus();
          },
          { class: "primary" },
        ),
      index > 0 &&
        button("Back", () => {
          show(index - 1);
          heading.focus();
        }),
      button("Start again", reset),
    );
  }

  const element = h(
    "div",
    { class: "stage" },
    heading,
    explanation,
    buttons,
    figure(
      1,
      strip.element,
      "The forged copy as an honest node sees it. Where the attacker has changed a hash, the colours no longer continue in the next block.",
    ),
    h(
      "div",
      { class: "columns" },
      h("section", null, h("h3", null, `Block ${number(height)} before and after`), changes),
      h(
        "section",
        null,
        h("h3", null, "What the attacker has done so far"),
        trail,
        !isStaking() &&
          h(
            "p",
            { class: "note" },
            `The whole forgery took this computer ${duration(seconds)}. An attacker also has to overtake everybody who is still mining.`,
          ),
      ),
    ),
    messages,
  );
  show(0);
  requestAnimationFrame(() => strip.reveal(height));
  return element;
}

function changeTable(before, after) {
  const rows = [
    [
      "Payment",
      ...[before, after].map(({ transactions }, side) =>
        describe(changed(before, after)[side] ?? transactions[0].transaction),
      ),
    ],
    ["Merkle root", chip(before.header.merkle_root), chip(after.header.merkle_root)],
    ["State root", chip(before.header.state_root), chip(after.header.state_root)],
    ["Nonce", number(before.header.nonce), number(after.header.nonce)],
    ["Hash", chip(before.hash), chip(after.hash)],
  ];
  return h(
    "div",
    { class: "scroll", tabindex: "0", role: "region", "aria-label": "Comparison" },
    h(
      "table",
      { class: "comparison" },
      h("thead", null, h("tr", null, h("td"), h("th", null, "Original"), h("th", null, "Forged"))),
      h(
        "tbody",
        null,
        rows
          .filter(([name]) => name !== "Nonce" || !isStaking())
          .map(([name, left, right]) =>
            h(
              "tr",
              null,
              h("th", { scope: "row" }, name),
              h("td", null, left),
              h("td", null, right),
            ),
          ),
      ),
    ),
  );
}

/** The transaction that differs, as it was and as it is. */
function changed(before, after) {
  const position = before.transactions.findIndex(
    ({ hash }, i) => hash !== after.transactions[i].hash,
  );
  return [before.transactions[position]?.transaction, after.transactions[position]?.transaction];
}

function summary({ blocks }) {
  const failures = blocks.reduce((total, block) => total + failedChecks(block).length, 0);
  return failures === 0
    ? "every check passes"
    : `${plural(failures, "check")} ${failures === 1 ? "fails" : "fail"}`;
}

function messageList({ blocks }) {
  const broken = blocks.filter((block) => failedChecks(block).length > 0);
  if (broken.length === 0) return null;
  return h(
    "details",
    null,
    h("summary", null, "What the node says, word for word"),
    h(
      "dl",
      { class: "facts-list" },
      broken.map((block) => [
        h("dt", null, `Block ${number(block.height)}`),
        h(
          "dd",
          null,
          h(
            "ul",
            null,
            failedChecks(block).map(({ message }) => h("li", null, message)),
          ),
        ),
      ]),
    ),
  );
}
