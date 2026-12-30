"""Where everyone stands inside a place. A position is [x, y], fractions of the place (0..1, y down), drawn in the TUI's
position box. A place is FT_W x FT_H feet, so combat distances (feet) map onto it.
Entry points - where you appear arriving from a neighbour - lie on the edge facing that neighbour on the map. The import
step writes entries and character positions into seed.json (.claude/skills/import-scanario/scripts/positions.py); the game
uses this same code for anything the seed lacks."""
import zlib

FT_W, FT_H = 60, 40


def edge_toward(dx, dy, inset=0.08):
    """The point on the place's edge in direction (dx, dy) from its centre."""
    if not dx and not dy:
        return [0.5, 1 - inset]
    t = min((0.5 - inset) / abs(dx) if dx else 9, (0.5 - inset) / abs(dy) if dy else 9)
    return [round(0.5 + dx * t, 2), round(0.5 + dy * t, 2)]


def entries(lid, locations, map_page):
    """{neighbour id: [x, y]} for every exit of lid. Neighbours on the same map page: the edge facing them. On another page
    (into or out of a building): spread along the top edge inside, the bottom edge outside."""
    loc = locations[lid]
    page, lab = map_page(loc["name"])
    out, other = {}, []
    for e in loc.get("exits", {}).values():
        to = e["to"]
        p2, l2 = map_page(locations[to]["name"]) if to in locations else (None, None)
        if lab and l2 and p2 == page and (l2[1], l2[2]) != (lab[1], lab[2]):
            out[to] = edge_toward(l2[1] - lab[1], l2[2] - lab[2])
        elif to not in out:
            other.append(to)
    y = 0.08 if loc.get("setting") == "interior" else 0.92
    for i, to in enumerate(dict.fromkeys(other)):
        out[to] = [round((i + 1) / (len(other) + 1), 2), y]
    return out


def default_pos(cid):
    """A stable spot away from the edges (where the entries are) for someone with no assigned position."""
    h = zlib.crc32(cid.encode())
    return [round(0.2 + (h % 61) / 100, 2), round(0.25 + (h // 61 % 51) / 100, 2)]
