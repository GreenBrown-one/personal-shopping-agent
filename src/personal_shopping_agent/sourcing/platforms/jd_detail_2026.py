"""Inert reader for the 2026 JD item page (``div.sku-title`` / ``product-price-panel`` layout).

The page is rendered by script, so only what the saved or collected snapshot contains is read.
Elements are selected by stable class names and their ancestry, never by position, so wrappers
that browsers insert (for example ``<font>`` from page translation) do not change the result.
Nothing in the page is executed; unknown or missing fields stay missing.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser

_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
)
_SKIPPED_TAGS = frozenset({"script", "style", "noscript", "template"})
MAXIMUM_NODES = 200_000


@dataclass(slots=True)
class _Node:
    tag: str
    classes: frozenset[str]
    parent: "_Node | None" = None
    children: list["_Node | str"] = field(default_factory=list["_Node | str"])

    def has(self, name: str) -> bool:
        return name in self.classes

    def has_prefix(self, prefix: str) -> bool:
        return any(value.startswith(prefix) for value in self.classes)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node(tag="#root", classes=frozenset())
        self._current = self.root
        self._skip_depth = 0
        self._nodes = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth or tag in _SKIPPED_TAGS:
            if tag not in _VOID_TAGS:
                self._skip_depth += 1
            return
        self._nodes += 1
        if self._nodes > MAXIMUM_NODES:
            raise ValueError("JD detail snapshot has too many elements")
        classes = frozenset((dict(attrs).get("class") or "").split())
        node = _Node(tag=tag, classes=classes, parent=self._current)
        self._current.children.append(node)
        if tag not in _VOID_TAGS:
            self._current = node

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth:
            self._skip_depth -= 1
            return
        node: _Node | None = self._current
        while node is not None and node is not self.root and node.tag != tag:
            node = node.parent
        if node is not None and node is not self.root:
            self._current = node.parent or self.root

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._current.children.append(data)


def _walk(node: _Node) -> Iterator[_Node]:
    for child in node.children:
        if isinstance(child, _Node):
            yield child
            yield from _walk(child)


def _text(node: _Node) -> str:
    parts: list[str] = []

    def collect(current: _Node) -> None:
        for child in current.children:
            if isinstance(child, str):
                parts.append(child)
            else:
                collect(child)

    collect(node)
    return " ".join("".join(parts).split())


def _first(root: _Node, predicate: Callable[[_Node], bool]) -> _Node | None:
    return next((node for node in _walk(root) if predicate(node)), None)


def _all(root: _Node, predicate: Callable[[_Node], bool]) -> list[_Node]:
    return [node for node in _walk(root) if predicate(node)]


def _first_text(root: _Node, predicate: Callable[[_Node], bool]) -> str | None:
    node = _first(root, predicate)
    value = None if node is None else _text(node)
    return value or None


@dataclass(frozen=True, slots=True)
class JD2026Variant:
    """One variant option as displayed; the 2026 DOM exposes no per-option SKU."""

    attribute: str
    value: str
    selected: bool
    out_of_stock: bool


@dataclass(frozen=True, slots=True)
class JD2026Detail:
    """Fields read from a 2026 item page; every field may be missing."""

    title: str | None
    displayed_price: str | None
    price_label: str | None
    list_price: str | None
    seller: str | None
    region: str | None
    specifications: tuple[tuple[str, str], ...]
    variants: tuple[JD2026Variant, ...]


def is_jd_2026_detail(html: str) -> bool:
    """Return whether the snapshot uses the 2026 item layout."""

    return "sku-title-name" in html


def _pair(item: _Node, key_class: str, value_class: str) -> tuple[str, str] | None:
    key = _first_text(item, lambda node: node.has(key_class))
    value = _first_text(item, lambda node: node.has(value_class))
    return (key, value) if key and value else None


def parse_jd_2026_detail(html: str) -> JD2026Detail:
    """Read the 2026 item layout from inert HTML."""

    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    root = builder.root

    specifications: dict[str, str] = {}
    for block in _all(root, lambda node: node.has("highlight-attrs")):
        for item in _all(block, lambda node: node.has("item")):
            # Highlight cards show the value in `.title` and the key in `.desc`.
            pair = _pair(item, "desc", "title")
            if pair is not None:
                specifications.setdefault(pair[0], pair[1])
    for block in _all(root, lambda node: node.has("attribute")):
        for item in _all(block, lambda node: node.has("item")):
            pair = _pair(item, "label", "value")
            if pair is not None:
                specifications.setdefault(pair[0], pair[1])

    variants: list[JD2026Variant] = []
    for group in _all(root, lambda node: node.has("specification-group")):
        attribute = _first_text(group, lambda node: node.has("specification-group-label"))
        if attribute is None:
            continue
        for option in _all(group, lambda node: node.has("specification-item-sku")):
            value = _first_text(option, lambda node: node.has("specification-item-sku-text"))
            if value:
                variants.append(
                    JD2026Variant(
                        attribute=attribute,
                        value=value,
                        selected=option.has("specification-item-sku--selected"),
                        out_of_stock=option.has("specification-item-sku--lack"),
                    )
                )

    shop = _first(root, lambda node: node.has("top-shop-info"))
    region = _first(
        root,
        lambda node: node.has_prefix("jd_area_text_") and not node.has_prefix("jd_area_text_wrap"),
    )
    return JD2026Detail(
        title=_first_text(root, lambda node: node.has("sku-title-name")),
        displayed_price=_first_text(root, lambda node: node.has("product-price--value")),
        price_label=_first_text(root, lambda node: node.has("product-price--activity-item--tag")),
        list_price=_first_text(root, lambda node: node.has("product-price--gray-line-through")),
        seller=None if shop is None else _first_text(shop, lambda node: node.has("top-name")),
        region=None if region is None else (_text(region) or None),
        specifications=tuple(specifications.items()),
        variants=tuple(variants),
    )
