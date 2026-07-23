"""A tolerant parser for curly-brace configuration trees (SR Linux, Junos-style).

SR Linux's `info from running` emits the running datastore as a nested block tree:

    interface ethernet-1/1 {
        admin-state enable
        description "to-r2"
        subinterface 0 {
            ipv4 {
                address 10.0.0.1/30 {
                }
            }
        }
    }

This module turns that text into a `Node` tree. It deliberately knows nothing about
SR Linux semantics — vendor meaning lives in the parser plugins — so the same
tokenizer serves any brace-structured NOS.

Two real-world properties of Oxidized-captured configs drive the design:

* **Multi-line quoted values.** `login-banner "...ASCII art..."` spans many lines and
  its content contains braces. Quoted strings are consumed verbatim so banner art can
  never be mistaken for structure.
* **Truncated captures.** A backup can lose its head (see `docs`/Phase-3 notes), which
  leaves unbalanced closing braces. Parsing is therefore tolerant: a stray `}` at depth
  zero is ignored rather than raising, so a partial config still yields the sections it
  does contain.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

# A leaf value is either a scalar or a leaf-list (`services [ gnmi gnoi ]`).
LeafValue = str | list[str]


@dataclass
class Node:
    """One block in the configuration tree.

    `keyword` is the block's type (`interface`), `name` its instance key
    (`ethernet-1/1`), or None for singleton blocks such as `system {`.
    """

    keyword: str = ""
    name: str | None = None
    leaves: dict[str, LeafValue] = field(default_factory=dict)
    children: list[Node] = field(default_factory=list)

    # ------------------------------------------------------------------ #
    # Lookups
    # ------------------------------------------------------------------ #
    def block(self, keyword: str, name: str | None = None) -> Node | None:
        """First child matching `keyword` (and `name`, when given)."""
        for child in self.children:
            if child.keyword == keyword and (name is None or child.name == name):
                return child
        return None

    def blocks(self, keyword: str) -> list[Node]:
        """All children matching `keyword`, in configuration order."""
        return [c for c in self.children if c.keyword == keyword]

    def path(self, *keywords: str) -> Node | None:
        """Follow a chain of singleton block keywords, e.g. `path("protocols", "bgp")`."""
        node: Node | None = self
        for kw in keywords:
            if node is None:
                return None
            node = node.block(kw)
        return node

    def leaf(self, key: str, default: LeafValue | None = None) -> LeafValue | None:
        """A scalar/leaf-list value on this block."""
        return self.leaves.get(key, default)

    def leaf_str(self, key: str) -> str | None:
        """A leaf coerced to a single string (first element of a leaf-list)."""
        val = self.leaves.get(key)
        if isinstance(val, list):
            return val[0] if val else None
        return val

    def walk(self) -> Iterator[Node]:
        """Depth-first iteration over this node and all descendants."""
        yield self
        for child in self.children:
            yield from child.walk()


def _split_header(header: str) -> tuple[str, str | None]:
    """Split a block header into (keyword, name).

    `interface ethernet-1/1` -> ("interface", "ethernet-1/1")
    `system`                 -> ("system", None)
    `file messages`          -> ("file", "messages")

    Anything past the first token becomes the name, so multi-token keys such as
    `address 10.0.0.1/30` survive intact.
    """
    parts = header.split(None, 1)
    if not parts:
        return "", None
    keyword = parts[0]
    name = parts[1].strip() if len(parts) > 1 else None
    if name:
        name = _unquote(name)
    return keyword, name


def _unquote(value: str) -> str:
    """Strip one layer of surrounding double quotes."""
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    return value


def _parse_leaf(line: str) -> tuple[str, LeafValue]:
    """Split `key value` into a (key, value) pair; a bare `key` becomes an empty string."""
    parts = line.split(None, 1)
    key = parts[0]
    value = _unquote(parts[1].strip()) if len(parts) > 1 else ""
    return key, value


class _Reader:
    """Line cursor that transparently joins multi-line quoted values and leaf-lists."""

    def __init__(self, text: str):
        self._lines = text.splitlines()
        self._i = 0

    def __iter__(self) -> Iterator[str]:
        while self._i < len(self._lines):
            raw = self._lines[self._i]
            self._i += 1
            line = raw.strip()
            if not line or line.startswith("#"):
                continue  # blank lines and `#`/`###` annotations carry no structure
            if _opens_quote(line):
                line = self._join_until(line, closer='"')
            elif line.endswith("[") or (" [" in line and "]" not in line):
                line = self._join_until(line, closer="]")
            yield line

    def _join_until(self, line: str, closer: str) -> str:
        """Consume following lines until `closer` completes the value."""
        buf = [line]
        while self._i < len(self._lines):
            nxt = self._lines[self._i]
            self._i += 1
            buf.append(nxt.strip())
            if closer == '"':
                if nxt.rstrip().endswith('"'):
                    break
            elif nxt.strip().startswith("]") or nxt.rstrip().endswith("]"):
                break
        return " ".join(buf) if closer == "]" else "\n".join(buf)


def _opens_quote(line: str) -> bool:
    """True when a line starts a quoted value that is not closed on the same line."""
    idx = line.find('"')
    if idx == -1:
        return False
    # An odd number of quotes means the string continues onto the next line.
    return line.count('"') % 2 == 1


def _parse_leaf_list(line: str) -> tuple[str, list[str]] | None:
    """Parse `services [ gnmi gnoi ]` (already joined onto one line) into a leaf-list."""
    if "[" not in line or "]" not in line:
        return None
    key, _, rest = line.partition("[")
    key = key.strip()
    if not key or " " in key:
        return None
    items = rest.rpartition("]")[0].replace(",", " ").split()
    return key, [_unquote(i) for i in items]


def parse_config(text: str) -> Node:
    """Parse a curly-brace configuration into a tree rooted at an unnamed `Node`.

    Tolerant by design: unbalanced closing braces are ignored and an unterminated
    block at EOF is kept with whatever it accumulated, so truncated Oxidized captures
    still parse into usable sections.
    """
    root = Node(keyword="", name=None)
    stack: list[Node] = [root]

    for line in _Reader(text or ""):
        if line == "}":
            if len(stack) > 1:
                stack.pop()
            continue

        if line.endswith("{"):
            keyword, name = _split_header(line[:-1].strip())
            if not keyword:
                continue
            node = Node(keyword=keyword, name=name)
            stack[-1].children.append(node)
            stack.append(node)
            continue

        # A block that closes on the same line, e.g. `address 10.0.0.1/30 { }`.
        if line.endswith("}") and "{" in line:
            header, _, _ = line.partition("{")
            keyword, name = _split_header(header.strip())
            if keyword:
                stack[-1].children.append(Node(keyword=keyword, name=name))
            continue

        leaf_list = _parse_leaf_list(line)
        if leaf_list is not None:
            stack[-1].leaves[leaf_list[0]] = leaf_list[1]
            continue

        key, value = _parse_leaf(line)
        if key:
            stack[-1].leaves[key] = value

    return root
