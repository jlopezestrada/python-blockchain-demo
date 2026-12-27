"""The web interface, checked without a browser: what is served, and that its parts fit together."""

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from http.client import HTTPConnection
from pathlib import Path
from typing import Any, cast

import pytest

import blockchain_demo
from blockchain_demo.blockchain import Blockchain
from blockchain_demo.config import ChainConfig
from blockchain_demo.merkle import merkle_root
from blockchain_demo.network.node import Node
from blockchain_demo.network.playground import Playground
from blockchain_demo.network.routes import Router
from blockchain_demo.network.server import NodeServer
from blockchain_demo.utils import MAX_INT, canonical_json, sha256_hex
from blockchain_demo.wallet import Wallet

PACKAGE = Path(blockchain_demo.__file__).parent
WEB = PACKAGE / "web"
FILES = sorted(path for path in WEB.iterdir() if path.is_file())
SCRIPTS = {path.name: path.read_text("utf-8") for path in FILES if path.suffix == ".js"}
INDEX = (WEB / "index.html").read_text("utf-8")
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def imports_of(script: str) -> list[tuple[str, str]]:
    """Return the (file, name) pairs that a script imports."""
    found = re.findall(r'^import \{([^}]*)\} from "/([\w.]+)";$', script, re.MULTILINE)
    return [(file, name) for names, file in found for name in re.findall(r"\w+", names)]


def api_calls() -> list[tuple[str, str, str]]:
    """Return (function, method, path) for every request that api.js can make."""
    pattern = r"^  (\w+): \([^)]*\) => (get|post)\(([\"`])(/api/.*?)\3"
    found = re.findall(pattern, SCRIPTS["api.js"], re.MULTILINE)
    return [(name, method.upper(), path) for name, method, _, path in found]


# --- What is served --------------------------------------------------------------------


@pytest.fixture(scope="module")
def server() -> Iterator[NodeServer]:
    node = Node(Blockchain(ChainConfig(leading_zeros=0)))
    server = NodeServer(node, port=0)
    server.start()
    yield server
    server.stop()
    node.stop()


def fetch(server: NodeServer, path: str) -> tuple[int, dict[str, str], bytes]:
    connection = HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.name)
def test_every_file_is_served_with_its_type(server: NodeServer, path: Path) -> None:
    status, headers, content = fetch(server, f"/{path.name}")
    assert status == 200
    assert headers["Content-Type"] == TYPES[path.suffix]
    assert content == path.read_bytes()


def test_the_front_page_may_only_load_things_from_its_own_server(server: NodeServer) -> None:
    status, headers, content = fetch(server, "/")
    assert status == 200
    assert content == (WEB / "index.html").read_bytes()
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert "unsafe" not in headers["Content-Security-Policy"]


# --- What the files may contain --------------------------------------------------------


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.name)
def test_nothing_is_loaded_from_elsewhere(path: Path) -> None:
    text = path.read_text("utf-8")
    # The name of the SVG language looks like an address, but nobody ever opens it.
    addresses = set(re.findall(r"\b(?:https?|wss?)://\w[^\s\"'`)]*", text))
    assert addresses <= {"http://www.w3.org/2000/svg"}
    assert not re.findall(r"[\"'(=]//\w", text)
    assert "@import" not in text
    assert "url(" not in text


@pytest.mark.parametrize("name", SCRIPTS)
def test_scripts_never_turn_data_into_markup_or_code(name: str) -> None:
    forbidden = (
        r"innerHTML|outerHTML|insertAdjacentHTML|createContextualFragment|DOMParser|srcdoc"
        r"|document\.write|\beval\(|new Function|javascript:"
        # The content security policy would block these.
        r"|cssText|\bstyle:|setAttribute\(\"(?:style|on)|\bon(?:click|input|submit|load|error)\b"
    )
    assert re.findall(forbidden, SCRIPTS[name]) == []


def test_the_page_has_no_inline_code_or_styles() -> None:
    assert re.findall(r"\s(?:on\w+|style)\s*=", INDEX) == []
    assert "<style" not in INDEX
    assert re.findall(r"<script([^>]*)>(.*?)</script>", INDEX, re.DOTALL) == [
        (' type="module" src="/app.js"', "")
    ]


def test_the_wording_is_honest() -> None:
    everything = "\n".join([INDEX, *SCRIPTS.values()]).lower()
    assert re.findall(r"immutable|unbreakable|unhackable|cannot be changed", everything) == []
    assert "tamper-evident, and expensive to rewrite" in everything


# --- How the files fit together --------------------------------------------------------


def test_every_file_is_used() -> None:
    used = set(re.findall(r'(?:href|src)="/([\w.]+)"', INDEX))
    for script in SCRIPTS.values():
        used |= {file for file, _ in imports_of(script)}
    assert used | {"index.html"} == {path.name for path in FILES}


@pytest.mark.parametrize("name", SCRIPTS)
def test_every_import_exists_and_is_used(name: str) -> None:
    script = SCRIPTS[name]
    assert len(re.findall(r"^import ", script, re.MULTILINE)) == len(
        {file for file, _ in imports_of(script)}
    )
    for file, imported in imports_of(script):
        exported = rf"^export (?:async )?(?:function|const|class) {imported}\b"
        assert re.search(exported, SCRIPTS[file], re.MULTILINE), f"{file} has no {imported}"
        assert len(re.findall(rf"\b{imported}\b", script)) > 1, f"{imported} is not used"


def test_every_api_path_exists_in_the_server() -> None:
    calls = api_calls()
    assert len(calls) == SCRIPTS["api.js"].count("/api/")
    node = Node(Blockchain(ChainConfig(leading_zeros=0)))
    # The router only looks at whether there is a playground, and find() calls nothing.
    router = Router(node, cast(Playground, object()))
    for _, method, path in calls:
        local = re.sub(r"\$\{[^}]*\}", "x", path).partition("?")[0].removeprefix("/api")
        route, _ = router.find(method, local)  # raises an error when there is none
        assert route.method == method


def test_every_api_function_exists_and_is_used() -> None:
    defined = {name for name, _, _ in api_calls()}
    used: set[str] = set()
    for name, script in SCRIPTS.items():
        if name != "api.js":
            used |= set(re.findall(r"\bapi\.(\w+)\(", script))
    assert used == defined


def test_every_link_leads_to_a_view() -> None:
    routes = [
        re.compile(pattern.replace("\\/", "/"))
        for pattern in re.findall(r"^  \[/(\^.*\$)/, ", SCRIPTS["app.js"], re.MULTILINE)
    ]
    assert len(routes) == 11
    links = set(re.findall(r"#(/[^\"`]*)[\"`]", "\n".join([INDEX, *SCRIPTS.values()])))
    links |= set(re.findall(r'^    "(/[^"]*)",$', SCRIPTS["view_learn.js"], re.MULTILINE))
    assert {"/", "/send", "/tamper", "/network", "/contracts", "/learn", "/block/1"} <= links
    links -= {"/${path}", "/${section}"}
    for link in links:
        # What is filled in is a hash, a height, an address or a name.
        path = re.sub(r"\$\{[^}]*\}", "x1", link)
        assert any(route.match(path) for route in routes), link


def test_every_kind_of_broken_rule_has_a_name() -> None:
    codes = set(re.findall(r'Issue\(\s*"(\w+)"', (PACKAGE / "validation.py").read_text("utf-8")))
    codes |= set(re.findall(r'return "(\w+)", ', (PACKAGE / "consensus.py").read_text("utf-8")))
    assert {"broken_link", "bad_proof", "bad_merkle_root", "bad_seal"} <= codes
    named = SCRIPTS["words.js"].partition("const CHECKS = {")[2].partition("};")[0]
    assert codes <= set(re.findall(r"^  (\w+):", named, re.MULTILINE))


# --- With a JavaScript engine ----------------------------------------------------------


def run_node(folder: Path, *args: str, program: str | None = None) -> str:
    result = subprocess.run(
        ["node", *args],
        cwd=folder,
        input=program,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture(scope="module")
def modules(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return a folder with the scripts in a form that node accepts as modules."""
    folder = tmp_path_factory.mktemp("web")
    for name, script in SCRIPTS.items():
        # The extension tells every version of node that this is a module.
        text = re.sub(r'from "/(\w+)\.js"', r'from "./\1.mjs"', script)
        (folder / name).with_suffix(".mjs").write_text(text, encoding="utf-8")
    return folder


@needs_node
def test_the_syntax_is_right(modules: Path) -> None:
    files = sorted(path.name for path in modules.glob("*.mjs"))
    assert len(files) == len(SCRIPTS)
    for file in files:
        run_node(modules, "--check", file)


@needs_node
def test_the_browser_computes_the_same_hashes(modules: Path) -> None:
    """The page claims to recompute hashes, roots and signatures. Compare with Python."""
    alice, bob = (Wallet.from_demo_name(name) for name in ("alice", "bob"))
    chain = Blockchain(ChainConfig(leading_zeros=1, allocations={alice.address: 100}))
    # Everything that is awkward to write as JSON: accents, emoji, quotes, control characters.
    payment = alice.transfer(chain, bob.address, 5, memo='caf\u00e9 \U0001f642 "\\/" \x7f\n\u2028')
    chain.add_transaction(payment)
    block = chain.mine_block(bob.address)
    assert block is not None
    value = {"b": [None, True, MAX_INT, "\x00\x1f"], "a": {"z": 1, "Z": -1}}
    messages = [b"a" * length for length in (0, 1, 55, 56, 63, 64, 65, 119, 120, 1000)]
    lists = [[sha256_hex(bytes([i])) for i in range(length)] for length in range(10)]
    given: dict[str, Any] = {
        "value": value,
        "header": block.header.to_dict(),
        "payment": payment.to_dict(),
        "messages": [message.hex() for message in messages],
        "lists": lists,
    }
    program = """
        import { readFileSync } from "node:fs";
        import * as hash from "./hash.mjs";
        import { addressOf, verifySignature } from "./signature.mjs";
        const given = JSON.parse(readFileSync("given.json", "utf-8"));
        const { header, payment } = given;
        const seal = hash.sealHash(header);
        console.log(JSON.stringify({
          json: hash.canonicalJson(given.value),
          digests: given.messages.map((text) => hash.toHex(hash.sha256(hash.fromHex(text)))),
          seal,
          block: hash.blockHash(seal, header.nonce, header.signature),
          valid: hash.meetsDifficulty(hash.blockHash(seal, header.nonce, ""), header.difficulty),
          target: hash.target(16),
          payment: hash.transactionHash(payment),
          roots: given.lists.map((leaves) => hash.merkleTree(leaves).hash),
          address: addressOf(payment.public_key),
          signature: verifySignature(payment),
          altered: verifySignature({ ...payment, amount: 6 }),
          foreign: verifySignature({ ...payment, public_key: "" }),
        }));
    """
    (modules / "given.json").write_text(json.dumps(given), encoding="utf-8")
    computed = json.loads(run_node(modules, "--input-type=module", "-", program=program))
    assert computed == {
        "json": canonical_json(value).decode("ascii"),
        "digests": [sha256_hex(message) for message in messages],
        "seal": block.header.seal_hash.hex(),
        "block": block.hash,
        "valid": True,
        "target": "0" + "f" * 63,
        "payment": payment.hash,
        "roots": [merkle_root(leaves) for leaves in lists],
        "address": alice.address,
        "signature": True,
        "altered": False,
        "foreign": False,
    }
