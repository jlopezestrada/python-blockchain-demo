// The hashes of the chain, computed again in the browser.
//
// The point of a blockchain is that nobody has to believe a server, so this page does not either:
// block hashes, Merkle roots and proofs are recomputed here from the data. The rules are the ones of
// utils.py, block.py and merkle.py, byte for byte.
//
// SHA-256 is written out because the one built into the browser only works on secure pages, and
// "http://" with an address other than this computer is not one.

const ROUND_CONSTANTS = new Uint32Array(64);
const INITIAL_STATE = new Uint32Array(8);

// The constants of SHA-256 are the first bits of the roots of the first primes: numbers in which
// nobody can have hidden anything.
(function computeConstants() {
  const primes = [];
  for (let candidate = 2; primes.length < 64; candidate += 1) {
    if (primes.every((prime) => candidate % prime !== 0)) primes.push(candidate);
  }
  const fraction = (value) => Math.floor((value - Math.floor(value)) * 2 ** 32);
  primes.forEach((prime, index) => {
    ROUND_CONSTANTS[index] = fraction(Math.cbrt(prime));
    if (index < 8) INITIAL_STATE[index] = fraction(Math.sqrt(prime));
  });
})();

function rotate(word, bits) {
  return (word >>> bits) | (word << (32 - bits));
}

/** Return the SHA-256 digest of some bytes. */
export function sha256(bytes) {
  const length = bytes.length;
  const padded = new Uint8Array(((length + 72) >> 6) << 6);
  padded.set(bytes);
  padded[length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(padded.length - 8, Math.floor(length / 2 ** 29));
  view.setUint32(padded.length - 4, length << 3);

  const state = Uint32Array.from(INITIAL_STATE);
  const words = new Uint32Array(64);
  for (let offset = 0; offset < padded.length; offset += 64) {
    for (let i = 0; i < 16; i += 1) words[i] = view.getUint32(offset + 4 * i);
    for (let i = 16; i < 64; i += 1) {
      const a = words[i - 15];
      const b = words[i - 2];
      const mixA = rotate(a, 7) ^ rotate(a, 18) ^ (a >>> 3);
      const mixB = rotate(b, 17) ^ rotate(b, 19) ^ (b >>> 10);
      words[i] = words[i - 16] + mixA + words[i - 7] + mixB;
    }
    let [a, b, c, d, e, f, g, last] = state;
    for (let i = 0; i < 64; i += 1) {
      const mixE = rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25);
      const choice = (e & f) ^ (~e & g);
      const first = (last + mixE + choice + ROUND_CONSTANTS[i] + words[i]) | 0;
      const mixA = rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22);
      const majority = (a & b) ^ (a & c) ^ (b & c);
      last = g;
      g = f;
      f = e;
      e = (d + first) | 0;
      d = c;
      c = b;
      b = a;
      a = (first + mixA + majority) | 0;
    }
    [a, b, c, d, e, f, g, last].forEach((word, index) => {
      state[index] += word;
    });
  }
  const digest = new Uint8Array(32);
  const output = new DataView(digest.buffer);
  state.forEach((word, index) => output.setUint32(4 * index, word));
  return digest;
}

// --- Bytes and text ----------------------------------------------------------------------------

export function toHex(bytes) {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function fromHex(text) {
  return Uint8Array.from(text.match(/../g) ?? [], (pair) => parseInt(pair, 16));
}

export function ascii(text) {
  return Uint8Array.from(text, (character) => character.charCodeAt(0));
}

export function join(...parts) {
  const result = new Uint8Array(parts.reduce((total, part) => total + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    result.set(part, offset);
    offset += part.length;
  }
  return result;
}

/** Write a value as the one JSON text that everybody hashes: sorted keys, no spaces, only ASCII. */
export function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value !== null && typeof value === "object") {
    const items = Object.keys(value)
      .sort()
      .map((key) => `${canonicalJson(key)}:${canonicalJson(value[key])}`);
    return `{${items.join(",")}}`;
  }
  return JSON.stringify(value).replace(
    /[\u007f-\uffff]/g,
    (character) => `\\u${character.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
}

// --- Blocks and transactions -------------------------------------------------------------------

export function transactionHash(transaction) {
  return toHex(sha256(ascii(canonicalJson(transaction))));
}

/** Return the text whose hash is the seal hash: every header field but the seal itself. */
export function sealText(header) {
  const { nonce: _nonce, signature: _signature, ...fields } = header;
  return canonicalJson(fields);
}

export function sealHash(header) {
  return toHex(sha256(ascii(sealText(header))));
}

/** The nonce as the 8 bytes that are hashed, in hex. */
export function nonceHex(nonce) {
  return BigInt(nonce).toString(16).padStart(16, "0");
}

export function blockHash(seal, nonce, signature) {
  return toHex(sha256(join(fromHex(seal), fromHex(nonceHex(nonce)), ascii(signature))));
}

const HASH_SPACE = 2n ** 256n;

/** The largest hash that is good enough for a difficulty, in hex. */
export function target(difficulty) {
  return ((HASH_SPACE - 1n) / BigInt(difficulty)).toString(16).padStart(64, "0");
}

export function meetsDifficulty(hash, difficulty) {
  return BigInt(`0x${hash}`) * BigInt(difficulty) < HASH_SPACE;
}

// --- Merkle trees ------------------------------------------------------------------------------

const LEAF = Uint8Array.of(0);
const INNER = Uint8Array.of(1);

export function leafNode(hash) {
  return toHex(sha256(join(LEAF, fromHex(hash))));
}

export function innerNode(left, right) {
  return toHex(sha256(join(INNER, fromHex(left), fromHex(right))));
}

/** Build the whole tree, so that it can be drawn.
 *
 * A node is {hash, level, leaf, left, right}. A node without a partner moves up unchanged, so it
 * can be the child of a node that is several levels higher.
 */
export function merkleTree(hashes) {
  let level = hashes.map((hash, leaf) => ({ hash: leafNode(hash), level: 0, leaf }));
  if (level.length === 0) return { hash: toHex(sha256(new Uint8Array())), level: 0, leaf: null };
  for (let height = 1; level.length > 1; height += 1) {
    const parents = [];
    for (let i = 0; i + 1 < level.length; i += 2) {
      const [left, right] = [level[i], level[i + 1]];
      parents.push({ hash: innerNode(left.hash, right.hash), level: height, left, right });
    }
    if (level.length % 2 === 1) parents.push(level[level.length - 1]);
    level = parents;
  }
  return level[0];
}
