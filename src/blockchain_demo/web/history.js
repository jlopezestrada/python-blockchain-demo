// What this page has seen of the block tree of each node.
//
// A node only tells what it knows. While the network is cut, node A cannot know the blocks of node
// B, but the page talks to a playground that reports the tip of every node, and can remember.

const WINDOW = 500;

/** Block hash -> {hash, height, previous}. `previous` is null when it was never seen. */
const known = new Map();
/** Node name -> hash of its tip when it was last seen. */
const tips = new Map();
/** What has happened, the newest first. */
export const events = [];

/** Remember full blocks, as the API gives them. */
export function rememberBlocks(blocks) {
  for (const { hash, header } of blocks)
    known.set(hash, { hash, height: header.height, previous: header.previous_hash });
}

/** Remember where the nodes are, and note when one of them changes its mind. */
export function rememberNodes(nodes) {
  for (const { name, height, tip_hash: tip } of nodes) {
    const old = known.get(tips.get(name));
    if (old?.hash === tip) continue;
    // One block higher is nearly always one block more. When it is not, the real block, which
    // arrives later with `rememberBlocks`, corrects the guess.
    if (!known.has(tip))
      known.set(tip, { hash: tip, height, previous: old?.height === height - 1 ? old.hash : null });
    tips.set(name, tip);
    if (old) noteChange(name, old, tip);
  }
}

function noteChange(name, old, tip) {
  const now = path(tip);
  const ancestor = now.get(old.height);
  // No answer means that the page did not see enough blocks to tell.
  if (ancestor === undefined || ancestor === old.hash) return;
  const before = path(old.hash);
  const dropped = [...before]
    .filter(([height, hash]) => now.has(height) && now.get(height) !== hash)
    .map(([, hash]) => known.get(hash));
  events.unshift({ name, dropped, time: Date.now() });
  events.length = Math.min(events.length, 8);
}

/** Follow the previous hashes from a block. Returns height -> hash. */
export function path(tip) {
  const result = new Map();
  for (
    let block = known.get(tip);
    block && result.size < WINDOW;
    block = known.get(block.previous)
  ) {
    result.set(block.height, block.hash);
  }
  return result;
}
