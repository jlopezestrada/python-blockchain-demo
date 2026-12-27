// What the page knows about the node, refreshed again and again.

import { api } from "/api.js";
import { rememberNodes } from "/history.js";
import { rememberNames } from "/words.js";

/** The latest answers. Views read them and never change them. */
export const store = {
  status: null,
  /** Wallets and nodes of the playground, or null next to a plain node. */
  playground: null,
  contracts: [],
};

let contractsAt = null;

/** Ask the node for news.
 *
 * Returns a text that is different whenever something has happened that a view may want to show.
 */
export async function refreshStore() {
  const status = await api.status();
  const playground = status.playground ? await api.playground() : null;
  if (status.tip_hash !== contractsAt) {
    store.contracts = (await api.contracts()).contracts;
    contractsAt = status.tip_hash;
  }
  rememberNodes(playground?.nodes ?? []);
  rememberNames(playground?.wallets ?? [], store.contracts);
  store.status = status;
  store.playground = playground;
  return JSON.stringify([
    status.tip_hash,
    status.mempool_size,
    status.connected,
    status.peer_count,
    status.production.active,
    playground,
  ]);
}

/** The wallets as options of a select element. */
export function walletOptions(label = (wallet) => wallet.title) {
  return (store.playground?.wallets ?? []).map(({ name, address }) => {
    const title = name.charAt(0).toUpperCase() + name.slice(1);
    return [address, label({ name, address, title })];
  });
}

/** The name under which the server knows the wallet of an address. */
export function walletName(address) {
  return store.playground?.wallets.find((wallet) => wallet.address === address)?.name ?? address;
}

export function isStaking() {
  return store.status.consensus === "pos";
}
