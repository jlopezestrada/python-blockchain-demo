// Check the signature of a transaction in the browser. The same mathematics as crypto.py.
//
// Slow and simple. It only handles public information, so there is no secret to protect.

import { ascii, canonicalJson, fromHex, join, sha256 } from "/hash.js";

const P = 2n ** 256n - 2n ** 32n - 977n;
const N = 0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141n;
const G = [
  0x79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798n,
  0x483ada7726a3c4655da4fbfc0e1108a8fd17b448a68554199c47d08ffb10d4b8n,
];
const BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
const SIGNING_DOMAIN = "blockchain-demo/transaction\n";
const ACCOUNT_VERSION = 0x19;

function modulo(value, modulus) {
  const rest = value % modulus;
  return rest < 0n ? rest + modulus : rest;
}

function power(base, exponent, modulus) {
  let result = 1n;
  for (let square = modulo(base, modulus); exponent > 0n; exponent >>= 1n) {
    if (exponent & 1n) result = (result * square) % modulus;
    square = (square * square) % modulus;
  }
  return result;
}

// By Fermat's little theorem, because P and N are primes.
const inverse = (value, modulus) => power(value, modulus - 2n, modulus);

/** Add two points of the curve; null is the neutral element. */
function add(left, right) {
  if (left === null) return right;
  if (right === null) return left;
  const [x1, y1] = left;
  const [x2, y2] = right;
  if (x1 === x2 && modulo(y1 + y2, P) === 0n) return null;
  const slope =
    x1 === x2 ? 3n * x1 * x1 * inverse(2n * y1, P) : (y2 - y1) * inverse(modulo(x2 - x1, P), P);
  const x = modulo(slope * slope - x1 - x2, P);
  return [x, modulo(slope * (x1 - x) - y1, P)];
}

function multiply(scalar, point) {
  let result = null;
  for (let double = point; scalar > 0n; scalar >>= 1n) {
    if (scalar & 1n) result = add(result, double);
    double = add(double, double);
  }
  return result;
}

function toNumber(bytes) {
  return bytes.reduce((total, byte) => total * 256n + BigInt(byte), 0n);
}

function decodePublicKey(bytes) {
  const x = toNumber(bytes.slice(1));
  const root = power(x * x * x + 7n, (P + 1n) / 4n, P);
  if (x >= P || modulo(root * root - x * x * x - 7n, P) !== 0n) return null;
  const wantsOdd = bytes[0] === 3;
  return [x, (root % 2n === 1n) === wantsOdd ? root : P - root];
}

/** Return the address of a public key: a double hash with a checksum, written in Base58. */
export function addressOf(publicKey) {
  const payload = sha256(sha256(fromHex(publicKey))).slice(0, 20);
  const body = join(Uint8Array.of(ACCOUNT_VERSION), payload);
  let rest = toNumber(join(body, sha256(sha256(body)).slice(0, 4)));
  let text = "";
  for (; rest > 0n; rest /= 58n) text = BASE58[Number(rest % 58n)] + text;
  return text;
}

/** Tell whether the signature of a transaction was made with its public key. */
export function verifySignature(transaction) {
  const { signature, ...fields } = transaction;
  if (!/^0[23][0-9a-f]{64}$/.test(fields.public_key) || !/^[0-9a-f]{128}$/.test(signature))
    return false;
  const point = decodePublicKey(fromHex(fields.public_key));
  const r = BigInt(`0x${signature.slice(0, 64)}`);
  const s = BigInt(`0x${signature.slice(64)}`);
  if (point === null || r < 1n || r >= N || s < 1n || s > N / 2n) return false;
  const digest = toNumber(sha256(ascii(SIGNING_DOMAIN + canonicalJson(fields))));
  const inverted = inverse(s, N);
  const result = add(
    multiply(modulo(digest * inverted, N), G),
    multiply(modulo(r * inverted, N), point),
  );
  return result !== null && modulo(result[0], N) === r;
}
