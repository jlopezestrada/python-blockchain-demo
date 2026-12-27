// Everything this page asks the node, in one place. The node is the only server it talks to.

/** A refusal of the node, with the reason in its own words. */
export class ApiError extends Error {
  constructor(message, code) {
    super(message);
    this.code = code;
  }
}

async function request(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError("The node does not answer. Is the program still running?", "unreachable");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || body === null) {
    const { message, code } = body?.error ?? {};
    throw new ApiError(message ?? `The node answered with status ${response.status}.`, code);
  }
  return body;
}

const get = (path) => request(path);

const post = (path, body = {}) =>
  request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

const text = encodeURIComponent;

export const api = {
  status: () => get("/api/status"),
  latestBlocks: (limit) => get(`/api/blocks?limit=${limit}`),
  blocks: (start, limit) => get(`/api/blocks?start=${start}&limit=${limit}`),
  block: (id) => get(`/api/blocks/${text(id)}`),
  forks: () => get("/api/forks"),
  transaction: (hash) => get(`/api/transactions/${text(hash)}`),
  proof: (hash) => get(`/api/transactions/${text(hash)}/proof`),
  mempool: () => get("/api/mempool"),
  accounts: () => get("/api/accounts"),
  account: (address) => get(`/api/accounts/${text(address)}`),
  contracts: () => get("/api/contracts"),
  contract: (address) => get(`/api/contracts/${text(address)}`),
  dryRun: (address, call) => post(`/api/contracts/${text(address)}/dry-run`, call),
  examples: () => get("/api/examples"),
  validate: () => get("/api/validate"),
  peers: () => get("/api/peers"),

  // Only when the node belongs to a playground.
  playground: () => get("/api/playground"),
  createWallet: (name) => post("/api/playground/wallets", { name }),
  send: (transaction) => post("/api/playground/transactions", transaction),
  mine: (options) => post("/api/playground/mine", options),
  produce: (options) => post("/api/playground/production", options),
  setNode: (name, connected) => post(`/api/playground/nodes/${text(name)}`, { connected }),
  tamper: (edit) => post("/api/playground/tamper", edit),
};
