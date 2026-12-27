// The contracts on the chain, and the examples that can be deployed.

import { api } from "/api.js";
import { createSource } from "/code.js";
import { button, field, fill, h, number, select, whenChanged } from "/dom.js";
import { refusal, sentNotice } from "/forms.js";
import { store, walletName, walletOptions } from "/store.js";
import { playgroundHint, who } from "/words.js";

const CUSTOM = "custom";

export function contractsView() {
  const deployed = h("div");
  const examples = h("div");
  const drawDeployed = whenChanged((contracts) => fill(deployed, contractTable(contracts)));
  return {
    title: "Contracts",
    element: h(
      "div",
      null,
      h(
        "p",
        { class: "lead" },
        "A contract is a small program that is stored on the chain and can hold coins. Every node runs it and must get the same result, so it does what its code says, whoever would like something else.",
      ),
      h("section", null, h("h2", null, "On this chain"), deployed),
      h("section", null, h("h2", null, "Examples"), examples),
    ),
    async refresh() {
      drawDeployed((await api.contracts()).contracts);
      if (!examples.hasChildNodes()) fill(examples, exampleList((await api.examples()).examples));
    },
  };
}

function contractTable(contracts) {
  if (contracts.length === 0)
    return h(
      "p",
      { class: "empty" },
      "Nobody has deployed a contract yet. Take one of the examples below.",
    );
  return h(
    "div",
    { class: "scroll", tabindex: "0", role: "region", "aria-label": "Deployed contracts" },
    h(
      "table",
      null,
      h(
        "thead",
        null,
        h(
          "tr",
          null,
          h("th", null, "Contract"),
          h("th", null, "Deployed by"),
          h("th", { class: "figure" }, "Coins it holds"),
        ),
      ),
      h(
        "tbody",
        null,
        contracts.map(({ address, creator, balance }) =>
          h(
            "tr",
            null,
            h("td", null, who(address)),
            h("td", null, who(creator)),
            h("td", { class: "figure" }, number(balance)),
          ),
        ),
      ),
    ),
  );
}

function exampleList(examples) {
  const verb = store.playground ? "Read it and deploy it" : "Read it";
  return [
    h(
      "ul",
      { class: "examples" },
      examples.map(({ name, title, description }) =>
        h(
          "li",
          null,
          h("h3", null, title),
          h("p", null, description),
          h(
            "p",
            null,
            h("a", { href: `#/deploy/${name}`, "aria-label": `${verb}: ${title}` }, verb),
          ),
        ),
      ),
    ),
    store.playground &&
      h(
        "p",
        null,
        "Or ",
        h("a", { href: `#/deploy/${CUSTOM}` }, "write your own"),
        " in the same little language.",
      ),
  ];
}

// --- Deployment --------------------------------------------------------------------------------

const TEMPLATE = `; A doorbell: anybody can ring it, and it remembers how often that happened.
.name "doorbell"

    PUSH "rings"
    SLOAD               ; stack: rings so far
    PUSH 1
    ADD                 ; stack: rings
    DUP 0
    PUSH "rings"
    SSTORE              ; stack: rings
    LOG "ding dong"
    STOP
`;

export function deployView(page, name) {
  const element = h("div");
  const heading = document.createTextNode("Deploy a contract");
  return {
    title: "Deploy a contract",
    heading,
    element,
    async refresh() {
      if (element.hasChildNodes()) return;
      const { examples } = await api.examples();
      const custom = {
        name: CUSTOM,
        title: "Your own contract",
        description: "Write a program, one instruction per line. The examples show what there is.",
        source: TEMPLATE,
      };
      const example = name === CUSTOM ? custom : examples.find((item) => item.name === name);
      if (!example) {
        fill(
          element,
          h(
            "p",
            null,
            "There is no example with that name. ",
            h("a", { href: "#/contracts" }, "See all of them"),
            ".",
          ),
        );
        return;
      }
      heading.data = example.title;
      fill(element, deployment(example, page));
    },
  };
}

function deployment(example, page) {
  let editor = null;
  const code = h("div", null, createSource(example.source).element);
  function edit() {
    editor = h("textarea", {
      class: "source",
      spellcheck: "false",
      rows: "26",
      "aria-label": "Source code",
      value: example.source,
    });
    fill(code, editor);
    editor.focus();
    editButton.hidden = true;
  }
  const editButton = button("Edit a copy", edit);
  if (example.name === CUSTOM) edit();

  return [
    h("p", { class: "lead" }, example.description),
    h(
      "div",
      { class: "columns uneven code-left" },
      h("section", null, h("h2", null, "Source code"), code, store.playground && editButton),
      h(
        "aside",
        null,
        h("h2", null, "Deploy it"),
        store.playground
          ? deployForm(example, () => editor?.value ?? null, page)
          : playgroundHint("deploy it"),
        example.methods && [h("h2", null, "What it can do"), methodSummary(example.methods)],
      ),
    ),
  ];
}

function methodSummary(methods) {
  return h(
    "dl",
    { class: "methods" },
    methods.map(({ name, params, description }) => [
      h("dt", null, h("code", null, `${name}(${params.map((param) => param.name).join(", ")})`)),
      h("dd", null, description),
    ]),
  );
}

function deployForm(example, editedSource, page) {
  const sender = select(walletOptions());
  const name = h("input", {
    type: "text",
    maxlength: "40",
    required: true,
    value: example.name === CUSTOM ? "doorbell" : example.name,
  });
  const result = h("div", { class: "result", "aria-live": "polite" });
  const submit = h("button", { type: "submit", class: "primary" }, "Deploy");
  return h(
    "form",
    {
      on: {
        async submit(event) {
          event.preventDefault();
          const source = editedSource();
          const transaction = {
            wallet: walletName(sender.value),
            type: "deploy",
            name: name.value,
          };
          if (source === null) transaction.example = example.name;
          else transaction.source = source;
          submit.disabled = true;
          try {
            const sent = await api.send(transaction);
            fill(
              result,
              sentNotice(sent.hash, page),
              h(
                "p",
                null,
                "Once it is in a block, find it among the ",
                h("a", { href: "#/contracts" }, "contracts on this chain"),
                ".",
              ),
            );
          } catch (error) {
            fill(result, refusal(error.message));
          }
          submit.disabled = false;
          await page.update();
        },
      },
    },
    field("From", sender),
    field("Name", name),
    h(
      "p",
      { class: "note" },
      "The fee depends on the size, because all nodes store the code for ever. It is worked out for you.",
    ),
    submit,
    result,
  );
}
