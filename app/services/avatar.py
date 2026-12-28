"""The children's cut-paper figures: which parts there are, and the address of a drawing.

A figure is one choice from each part plus the child's favourite colour, which also colours the clothes.
The drawing itself, with its colours, is templates/avatar.svg.
"""

import json

from flask import current_app, url_for

COLORS = ("blue", "teal", "green", "yellow", "orange", "red", "pink", "purple")
# part -> its choices, by the names avatar.svg uses, with the words parents see. The first is the starting one.
PARTS = {
    "skin": {"light": "light", "peach": "peach", "honey": "honey", "tan": "tan", "brown": "brown", "deep": "deep"},
    "hair": {"short": "short", "buzz": "very short", "spiky": "spiky", "curls": "curls", "afro": "afro", "bob": "bob",
             "long": "long", "ponytail": "ponytail", "pigtails": "pigtails", "bun": "bun"},
    "haircolor": {"brown": "brown", "black": "black", "dark": "dark brown", "sandy": "sandy", "blond": "blond",
                  "ginger": "ginger", "auburn": "auburn", "silver": "silver"},
    "mouth": {"smile": "smile", "grin": "big grin", "cheeky": "cheeky"},
    "freckles": {"no": "none", "yes": "freckles"},
    "glasses": {"none": "none", "round": "round", "square": "square"},
    "clothes": {"tee": "T-shirt", "stripes": "stripes and shorts", "hoodie": "hoodie", "dungarees": "dungarees",
                "dress": "dress"},
    "extra": {"none": "none", "cap": "cap", "bow": "bow", "flower": "flower", "crown": "crown"},
    "size": {"medium": "medium", "small": "small", "tall": "tall"},
}
# skin -> its colour and the blush on it
SKINS = {
    "light": ("#fbdcc4", "#f3a48f"), "peach": ("#f3c6a0", "#e58f74"), "honey": ("#dfa878", "#cf7a58"),
    "tan": ("#c08552", "#a8593a"), "brown": ("#915c38", "#7a3b2a"), "deep": ("#714a34", "#97493a"),
}
# Where the figures stand in each landscape: pixels from the left, and from the bottom to their feet, in the 800 px wide
# picture. All on open ground, or behind something small that then covers a little of their legs.
PLACES = {
    "spring": ((262, 24), (186, 34), (378, 38), (570, 22), (628, 36), (548, 46)),
    "summer": ((254, 34), (318, 20), (426, 30), (572, 22), (606, 50), (190, 62)),
    "autumn": ((236, 22), (166, 32), (372, 30), (560, 24), (612, 42), (306, 42)),
    "winter": ((262, 24), (186, 34), (378, 34), (570, 20), (628, 36), (128, 36)),
}


def clean(choices) -> dict:
    """Every part with a known choice, whatever was sent or stored."""
    return {part: choices.get(part) if choices.get(part) in names else next(iter(names))
            for part, names in PARTS.items()}


def of(child) -> dict | None:
    """A child's saved figure, or None when no parent has made one yet."""
    return clean(json.loads(child["avatar"])) if child["avatar"] else None


def address(view: str, color: str, parts: dict) -> str:
    """The drawing's address says everything about it, so browsers can keep it for good."""
    return url_for("board.avatar", view=view, spec="-".join([color, *(parts[p] for p in PARTS)]),
                   v=current_app.config["BUILD"])


def child_address(child, view="face") -> str | None:
    parts = of(child)
    return address(view, child["color"], parts) if parts else None


def over_title(kids) -> list[dict]:
    """The faces that look over the title, with the colour of their hands."""
    return [{"id": kid["id"], "url": child_address(kid), "skin": SKINS[of(kid)["skin"]][0]} for kid in kids if kid["avatar"]]


def read_spec(spec: str) -> dict | None:
    """The opposite of address(): None unless every part is known."""
    color, *choices = spec.split("-")
    if color not in COLORS or len(choices) != len(PARTS):
        return None
    parts = dict(zip(PARTS, choices))
    return {"color": color, **parts} if parts == clean(parts) else None


def gear_for(look: str) -> str:
    """What to wear for the board's look, such as "season-winter weather-snow"."""
    if "weather-rain" in look or "weather-storm" in look:
        return "rain"
    return "warm" if "season-winter" in look or "weather-snow" in look else "everyday"


def in_scene(kids, look: str) -> list[dict]:
    """The figures standing in the season's landscape, the ones farthest back first. The plain board has none."""
    made = [k for k in kids if k["avatar"]] if look else []
    places = PLACES[look.split()[0].removeprefix("season-")] if look else ()
    if len(made) > len(places):
        places = [(round(800 * (i + .5) / len(made)), 20) for i in range(len(made))]
    # x is counted from the middle, because the landscape is centred.
    figures = [{"id": kid.get("id"), "url": child_address(kid, gear_for(look)), "size": of(kid)["size"], "x": x - 400, "y": y}
               for kid, (x, y) in zip(made, places)]
    return sorted(figures, key=lambda f: -f["y"])
