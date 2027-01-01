"""The tile board: the sizes of tiles, and which tiles belong together, as functions of the
tiles and of the phrases that gave them signals."""

from __future__ import annotations

from .events import Event

SIZES = ("word", "sticker", "card", "large")
# The groups of tiles that come with an interview pack: another pack swaps them.
PACK_GROUPS = ("prep", "agenda")
WORD, STICKER, CARD, LARGE = range(4)


def related_tiles(
    tiles: dict[str, Event], matched: dict[int, list[str]], tile_id: str
) -> list[str]:
    """Tiles that share a key word with this one, or got a signal from the same phrase."""
    mine = tile_keys(tiles[tile_id])
    together = {i for ids in matched.values() if tile_id in ids for i in ids}
    return [
        i for i, tile in tiles.items() if i != tile_id and (i in together or mine & tile_keys(tile))
    ]


def near_words(
    tiles: dict[str, Event], matched: dict[int, list[str]]
) -> dict[str, dict[str, list[str]]]:
    """Where each tile at the size of a word goes: beside the larger tile closest to it,
    2 words by a sticker, 4 by a card, 6 by a large tile. Closeness is the key words two
    tiles share plus the phrases that gave both a signal. The closest word sits next to
    the tile, the next one on the other side; a word with no close tile is not listed."""
    keys = {i: tile_keys(t) for i, t in tiles.items()}
    size = {i: SIZES.index(t["size"]) for i, t in tiles.items()}
    together: dict[str, list[int]] = {}
    for phrase, ids in matched.items():
        for i in set(ids):
            together.setdefault(i, []).append(phrase)
    small = [i for i in tiles if size[i] == WORD]
    hosts = [i for i in tiles if size[i] > WORD]
    pairs = []
    for w in small:
        for h in hosts:
            close = len(keys[w] & keys[h]) + len(
                set(together.get(w, [])) & set(together.get(h, []))
            )
            if close:
                rank = (-close, -size[h], tiles[h]["since"], small.index(w))
                pairs.append((*rank, h, w))
    placed: dict[str, list[str]] = {}
    taken: set[str] = set()
    for *_, h, w in sorted(pairs):
        beside = placed.setdefault(h, [])
        if w not in taken and len(beside) < 2 * size[h]:
            beside.append(w)
            taken.add(w)
    return {h: {"above": beside[::2][::-1], "below": beside[1::2]} for h, beside in placed.items()}


def tile_keys(tile: Event) -> set[str]:
    return {k.lower() for k in tile.get("keys") or []}
