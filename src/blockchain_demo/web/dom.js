// Small helpers to build the page.
//
// Everything that is shown goes through text nodes and never through HTML strings: a memo or the
// name of a contract is written by a stranger and must not be able to become part of the page.

const SVG = "http://www.w3.org/2000/svg";

/** Create an HTML element: h("p", { class: "note", on: { click } }, "text", otherElement). */
export function h(tag, options, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(options ?? {})) {
    if (name === "on") listen(element, value);
    else if (name in PROPERTIES) element[name] = value;
    else setAttribute(element, name, value);
  }
  element.append(...flatten(children));
  return element;
}

/** Create an SVG element with the same conventions. */
export function s(tag, options, ...children) {
  const element = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(options ?? {})) {
    if (name === "on") listen(element, value);
    else setAttribute(element, name, value);
  }
  element.append(...flatten(children));
  return element;
}

// These have to be set as properties, because the attribute is only their first value.
const PROPERTIES = { value: true, checked: true, disabled: true, selected: true };

function listen(element, listeners) {
  for (const [name, listener] of Object.entries(listeners))
    element.addEventListener(name, listener);
}

function setAttribute(element, name, value) {
  if (value === false || value === null || value === undefined) return;
  element.setAttribute(name, value === true ? "" : value);
}

function flatten(children) {
  return children
    .flat(Infinity)
    .filter((child) => child !== null && child !== undefined && child !== false);
}

/** Replace the content of an element. */
export function fill(element, ...children) {
  element.replaceChildren(...flatten(children));
  return element;
}

/** Return a function that calls `draw(value)` only when the value has really changed.
 *
 * The page asks the node for news all the time. Drawing the same things again would drop the
 * keyboard focus and the text that somebody is selecting.
 */
export function whenChanged(draw) {
  let previous;
  return (value) => {
    const current = JSON.stringify(value);
    if (current === previous) return;
    previous = current;
    draw(value);
  };
}

const ICONS = {
  check: "M3 8.5 6.5 12 13 4.5",
  cross: "M4 4 12 12M12 4 4 12",
  arrow: "M3 8H13M9 4 13 8 9 12",
};

/** Return a small drawing. It is decoration: the words next to it say the same. */
export function icon(name) {
  return s(
    "svg",
    { class: `icon icon-${name}`, viewBox: "0 0 16 16", "aria-hidden": "true", focusable: "false" },
    s("path", { d: ICONS[name] }),
  );
}

/** Say whether a check passed, with a drawing and words and not only with a colour. */
export function verdict(passed, ...words) {
  return h(
    "span",
    { class: passed ? "verdict passed" : "verdict failed" },
    icon(passed ? "check" : "cross"),
    h("span", null, ...words),
  );
}

/** A figure with a numbered caption, as in a textbook. */
export function figure(number, content, ...caption) {
  return h(
    "figure",
    null,
    content,
    h("figcaption", null, h("b", null, `Figure ${number}. `), ...caption),
  );
}

/** A button. The handler may be asynchronous; the button is off until it has finished. */
export function button(label, handler, options = {}) {
  const element = h("button", { type: "button", ...options }, label);
  element.addEventListener("click", async () => {
    element.disabled = true;
    try {
      await handler(element);
    } finally {
      const hadFocus = document.activeElement === document.body;
      element.disabled = false;
      if (hadFocus && element.isConnected) element.focus({ preventScroll: true });
    }
  });
  return element;
}

let fieldNumber = 0;

/** A labelled form control, with an optional hint below it. */
export function field(label, control, hint) {
  fieldNumber += 1;
  control.id ||= `field-${fieldNumber}`;
  const hintId = `${control.id}-hint`;
  if (hint) control.setAttribute("aria-describedby", hintId);
  return h(
    "div",
    { class: "field" },
    h("label", { for: control.id }, label),
    control,
    hint && h("p", { class: "hint", id: hintId }, hint),
  );
}

export function select(options, value) {
  const element = h(
    "select",
    null,
    options.map(([key, label]) => h("option", { value: key }, label)),
  );
  if (value !== undefined && options.some(([key]) => key === value)) element.value = value;
  return element;
}

// --- Numbers and times -------------------------------------------------------------------------

export function number(value) {
  return value.toLocaleString("en-US");
}

export function plural(count, one, many = `${one}s`) {
  return `${number(count)} ${count === 1 ? one : many}`;
}

/** Write a duration given in seconds with the precision that makes sense. */
export function duration(seconds) {
  if (seconds < 0.1) return `${Math.max(1, Math.round(seconds * 1000))} ms`;
  if (seconds < 10) return `${seconds.toFixed(1)} s`;
  if (seconds < 120) return `${Math.round(seconds)} s`;
  return `${Math.round(seconds / 60)} min`;
}

export function clockTime(timestamp) {
  const date = new Date(timestamp);
  const isToday = date.toDateString() === new Date().toDateString();
  return isToday
    ? date.toLocaleTimeString("en-GB")
    : date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

export function fullTime(timestamp) {
  return `${new Date(timestamp).toISOString().replace("T", " ").replace("Z", "")} UTC`;
}
