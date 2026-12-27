// Start of the page: finds out which view the address asks for and keeps it up to date.
//
// A view is a function that returns {title, element, refresh, close}. `refresh` is called when it
// appears and after every change in the node; `close`, if there is one, when the reader leaves.
// A title that is only known after a `refresh` is given as a text node in `heading`.

import { fill, h, icon, number, plural } from "/dom.js";
import { refreshStore, store } from "/store.js";
import { difficultyText } from "/words.js";
import { accountView } from "/view_account.js";
import { blockView } from "/view_block.js";
import { chainView } from "/view_chain.js";
import { contractView } from "/view_contract.js";
import { contractsView, deployView } from "/view_contracts.js";
import { learnView } from "/view_learn.js";
import { networkView } from "/view_network.js";
import { sendView } from "/view_send.js";
import { tamperView } from "/view_tamper.js";
import { transactionView } from "/view_transaction.js";

const POLL_INTERVAL = 1500;

// The second column is the entry of the navigation that the view belongs to.
const ROUTES = [
  [/^\/$/, "/", chainView],
  [/^\/block\/(\w+)$/, "/", blockView],
  [/^\/transaction\/(\w+)$/, "/", transactionView],
  [/^\/account\/(\w+)$/, "/", accountView],
  [/^\/send$/, "/send", sendView],
  [/^\/tamper$/, "/tamper", tamperView],
  [/^\/network$/, "/network", networkView],
  [/^\/contracts$/, "/contracts", contractsView],
  [/^\/contracts\/(\w+)$/, "/contracts", contractView],
  [/^\/deploy\/(\w+)$/, "/contracts", deployView],
  [/^\/learn(?:\/([\w-]+))?$/, "/learn", learnView],
];

const main = document.getElementById("main");
const facts = document.getElementById("facts");
const alarm = document.getElementById("alarm");

let view = null;
let signature = null;
/** The connection was lost while the view was being drawn. */
let incomplete = false;
let timer = null;

/** What the views may ask of the page around them. */
const page = {
  /** Look for news right now, after an action of the reader. */
  update: poll,
  go(path) {
    location.hash = `#${path}`;
  },
};

function show() {
  const path = location.hash.slice(1) || "/";
  const [match, section, create] = findRoute(path);
  view?.close?.();
  view = create(page, ...match.slice(1));
  fill(main, h("h1", null, view.heading ?? view.title), view.element);
  for (const link of document.querySelectorAll("#navigation a")) {
    if (link.getAttribute("href") === `#${section}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  refreshView();
}

function findRoute(path) {
  for (const [pattern, section, create] of ROUTES) {
    const match = pattern.exec(path);
    if (match) return [match, section, create];
  }
  return [[path], "", missingView];
}

function missingView() {
  return {
    title: "There is nothing here",
    element: h(
      "p",
      null,
      "This address does not lead anywhere. ",
      h("a", { href: "#/" }, "Go to the chain"),
      ".",
    ),
  };
}

async function refreshView() {
  const current = view;
  try {
    await current.refresh?.();
    if (current === view)
      document.title = `${main.querySelector("h1").textContent} · Blockchain demo`;
  } catch (error) {
    if (current !== view) return;
    // What was asked for is missing, or the connection was lost, which `poll` reports by itself.
    if (error.code === "unreachable") {
      incomplete = true;
      return;
    }
    if (!(error.code || "").length) console.error(error);
    fill(
      current.element,
      h("p", { class: "problem" }, icon("cross"), h("span", null, error.message)),
    );
  }
}

async function poll() {
  clearTimeout(timer);
  try {
    const latest = await refreshStore();
    if (alarm.hasChildNodes()) fill(alarm);
    showFacts();
    if (view === null) show();
    else if (latest !== signature || incomplete) {
      incomplete = false;
      await refreshView();
    }
    signature = latest;
  } catch (error) {
    fill(alarm, h("p", null, icon("cross"), h("span", null, error.message)));
  }
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(poll, POLL_INTERVAL);
}

function showFacts() {
  const { status } = store;
  const items = [
    `Node ${status.name}, height ${number(status.height)}`,
    difficultyText(status),
    status.mempool_size > 0 && `${plural(status.mempool_size, "transaction")} waiting`,
    status.peer_count > 0 && plural(status.peer_count, "peer"),
    !status.connected && "cut off from the network",
  ].filter(Boolean);
  const text = items.join(" · ");
  if (facts.textContent !== text) facts.textContent = text;
}

window.addEventListener("hashchange", () => {
  if (view === null) return;
  show();
  window.scrollTo(0, 0);
  main.focus({ preventScroll: true });
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) poll();
});
document.getElementById("skip").addEventListener("click", (event) => {
  // The part of the address after # is taken by the views.
  event.preventDefault();
  main.focus();
});

poll();
