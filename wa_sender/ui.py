"""Parsing of `uiautomator dump` XML and element lookup by selectors."""

import re
import xml.etree.ElementTree as ET

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


class Node:
    __slots__ = ("text", "desc", "rid", "cls", "package", "bounds")

    def __init__(self, attrs):
        self.text = attrs.get("text", "") or ""
        self.desc = attrs.get("content-desc", "") or ""
        self.rid = attrs.get("resource-id", "") or ""
        self.cls = attrs.get("class", "") or ""
        self.package = attrs.get("package", "") or ""
        m = _BOUNDS_RE.match(attrs.get("bounds", "") or "")
        self.bounds = tuple(int(v) for v in m.groups()) if m else (0, 0, 0, 0)

    @property
    def center(self):
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def top(self):
        return self.bounds[1]

    @property
    def bottom(self):
        return self.bounds[3]

    def __repr__(self):
        return f"Node(id={self.rid!r}, text={self.text!r}, desc={self.desc!r}, bounds={self.bounds})"


def _matches(node, matcher, pkg):
    for key, value in matcher.items():
        if key == "id":
            if node.rid != value.replace("{pkg}", pkg):
                return False
        elif key == "id_re":
            if not re.search(value.replace("{pkg}", pkg), node.rid):
                return False
        elif key == "class":
            if node.cls != value:
                return False
        elif key == "text":
            if not re.search(value, node.text.strip(), re.IGNORECASE):
                return False
        elif key == "desc":
            if not re.search(value, node.desc.strip(), re.IGNORECASE):
                return False
        else:
            raise ValueError(f"unknown matcher key: {key}")
    return True


class Screen:
    def __init__(self, xml, pkg):
        self.pkg = pkg
        root = ET.fromstring(xml)
        self.nodes = [Node(el.attrib) for el in root.iter("node")]

    @property
    def size(self):
        """(width, height) of the screen, taken from the largest element."""
        w = max((n.bounds[2] for n in self.nodes), default=1080)
        h = max((n.bounds[3] for n in self.nodes), default=1920)
        return w, h

    def find(self, selector):
        return [n for n in self.nodes if any(_matches(n, m, self.pkg) for m in selector)]

    def first(self, selector):
        found = self.find(selector)
        return found[0] if found else None

    def has_package(self, package):
        return any(n.package == package for n in self.nodes)

    def describe(self, limit=1500):
        """Short human-readable summary of what is on screen: texts, descriptions, ids."""
        parts = []
        for n in self.nodes:
            bits = []
            if n.text.strip():
                bits.append(repr(n.text.strip()[:80]))
            if n.desc.strip():
                bits.append(f"desc={n.desc.strip()[:80]!r}")
            if n.rid and bits:
                bits.append(f"id={n.rid.split('/')[-1]}")
            elif n.rid and n.cls.endswith(("Button", "EditText", "ImageView")):
                bits.append(f"id={n.rid.split('/')[-1]}")
            if bits:
                parts.append(" ".join(bits))
        text = " | ".join(parts) or "(no text or descriptions on screen)"
        return text if len(text) <= limit else text[:limit] + "..."

    def signature(self):
        return [(n.text, n.desc, n.rid, n.bounds) for n in self.nodes]
