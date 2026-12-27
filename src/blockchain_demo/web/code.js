// The source code of contracts, and a slow-motion replay of a call.

import { button, h, fill, number } from "/dom.js";
import { nameOf } from "/words.js";

// The words of a line: a text, a comment, or anything else up to a space.
const TOKENS = /"(?:[^"\\]|\\.)*"|[;#].*|[^\s;#"]+|\s+/g;

/** Show source code with line numbers. `mark(position)` points at an instruction of the program. */
export function createSource(source) {
  const instructions = [];
  const lines = source
    .replace(/\n$/, "")
    .split("\n")
    .map((text) => {
      const line = h("span", { class: "line" }, highlight(text));
      // Every line holds at most one instruction, in the order of the program.
      if (isInstruction(text)) instructions.push(line);
      return line;
    });
  const element = h(
    "pre",
    { class: "source", tabindex: "0", role: "region", "aria-label": "Source code" },
    lines,
  );
  let marked = null;
  return {
    element,
    mark(position) {
      marked?.classList.remove("current");
      marked = position === null ? null : instructions[position];
      if (!marked) return;
      marked.classList.add("current");
      element.scrollTop = marked.offsetTop - element.clientHeight / 2;
    },
  };
}

function isInstruction(text) {
  const [word] = (text.match(TOKENS) ?? []).filter((token) => token.trim() !== "");
  return (
    word !== undefined &&
    !/^[;#]/.test(word) &&
    !word.endsWith(":") &&
    word.toLowerCase() !== ".name"
  );
}

function highlight(text) {
  let first = true;
  const parts = (text.match(TOKENS) ?? []).map((token) => {
    if (token.trim() === "") return token;
    if (/^[;#]/.test(token)) return h("span", { class: "comment" }, token);
    const isFirst = first;
    first = false;
    if (token.startsWith('"')) return h("span", { class: "text" }, token);
    if (isFirst) return h("span", { class: token.endsWith(":") ? "label" : "word" }, token);
    return token;
  });
  return parts.length > 0 ? parts : " ";
}

/** Write a value of the machine: numbers as they are, texts in quotes, known addresses by name. */
export function showValue(value) {
  if (typeof value !== "string") return String(value);
  const name = nameOf(value);
  const isAddress = /^[BC][1-9A-HJ-NP-Za-km-z]{32,33}$/.test(value);
  return isAddress ? name : JSON.stringify(value);
}

export function showInstruction([word, operand]) {
  return operand === undefined ? word : `${word} ${showValue(operand)}`;
}

/** Walk through the steps of a call, one instruction at a time, next to the source. */
export function createTrace(steps, source) {
  const slider = h("input", {
    type: "range",
    min: "0",
    max: String(steps.length - 1),
    value: "0",
    "aria-label": "Step of the call",
  });
  const now = h("p", { class: "now" });
  const stack = h("ol", { class: "stack" });
  const rows = steps.map((step, index) =>
    h(
      "tr",
      { on: { click: () => show(index) } },
      h("td", { class: "figure" }, number(step.position)),
      h("td", null, h("code", null, showInstruction(step.instruction))),
      h("td", { class: "figure" }, number(step.gas_left)),
      h("td", null, h("code", null, step.stack.map(showValue).join("  "))),
    ),
  );
  const table = h(
    "div",
    { class: "scroll tall", tabindex: "0", role: "region", "aria-label": "All steps" },
    h(
      "table",
      { class: "trace" },
      h(
        "thead",
        null,
        h(
          "tr",
          null,
          h("th", { class: "figure" }, "Position"),
          h("th", null, "Instruction"),
          h("th", { class: "figure" }, "Gas left"),
          h("th", null, "Stack before it, top on the right"),
        ),
      ),
      h("tbody", null, rows),
    ),
  );
  let current = 0;

  function show(index) {
    rows[current].classList.remove("current");
    current = Math.min(steps.length - 1, Math.max(0, index));
    const step = steps[current];
    rows[current].classList.add("current");
    slider.value = String(current);
    source?.mark(step.position);
    fill(
      now,
      `Step ${number(current + 1)} of ${number(steps.length)}: `,
      h("code", null, showInstruction(step.instruction)),
      `, ${number(step.gas_left)} gas left`,
    );
    fill(
      stack,
      step.stack.length === 0
        ? h("li", { class: "muted" }, "the stack is empty")
        : step.stack.map((value) => h("li", null, h("code", null, showValue(value)))),
    );
    const row = rows[current];
    if (table.isConnected) table.scrollTop = row.offsetTop - table.clientHeight / 2;
  }
  slider.addEventListener("input", () => show(Number(slider.value)));

  const element = h(
    "div",
    { class: "replay" },
    now,
    h(
      "div",
      { class: "row" },
      button("Back", () => show(current - 1)),
      slider,
      button("Forward", () => show(current + 1)),
    ),
    stack,
    h(
      "p",
      { class: "note" },
      "The machine has no variables, only this stack of values. An instruction takes its operands from the right and puts the result back there.",
    ),
    h("details", null, h("summary", null, "All steps in a table"), table),
  );
  show(0);
  return element;
}
