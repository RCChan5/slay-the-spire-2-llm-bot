"""Write docs/stsbot_logic.drawio: the bot's decision flows as an editable draw.io file, one page per topic.

    python -m tools.make_drawio

Boxes are laid out in layers from the first box (draw.io's Arrange > Layout can tidy them further). Colours:
blue = the LLM decides, green = rules or the simulator decide, red = clicks in the game, grey = data files.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent.parent / "docs" / "stsbot_logic.drawio"

STYLE = {
    "start": "ellipse;whiteSpace=wrap;html=1;fillColor=#f5f5f5;strokeColor=#666666;fontStyle=1;",
    "step": "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#666666;",
    "decision": "rhombus;whiteSpace=wrap;html=1;fillColor=#e2ead9;strokeColor=#4f6b3a;",
    "rule": "rounded=1;whiteSpace=wrap;html=1;fillColor=#e2ead9;strokeColor=#4f6b3a;",
    "llm": "rounded=1;whiteSpace=wrap;html=1;fillColor=#dce7f2;strokeColor=#2f5d8a;fontStyle=1;",
    "act": "rounded=1;whiteSpace=wrap;html=1;fillColor=#f2dcd6;strokeColor=#a3392b;",
    "data": "shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;size=10;fillColor=#eeeeee;strokeColor=#888888;",
    "link": "shape=process;whiteSpace=wrap;html=1;fillColor=#fff2cc;strokeColor=#b48a00;",
}
SIZE = {"decision": (200, 110), "start": (180, 60), "data": (200, 80)}
W, H = 220, 70  # default box size
GAP_X, GAP_Y = 50, 70

# Each page: (name, [(id, label, kind)], [(from, to, label)])
PAGES = [
    ("Main loop", [
        ("look", "Look at the game", "start"),
        ("mouse", "Mouse moved or game not in front?", "decision"),
        ("pause", "Pause until the mouse is still for 5 s", "rule"),
        ("read", "Wait for hand, energy and End Turn to stop moving; read the text", "step"),
        ("bar", "Top bar: HP, gold, floor, deck size", "step"),
        ("same", "Same screen for 90 s?", "decision"),
        ("stuck", "Getting stuck (page)", "link"),
        ("which", "Which screen?", "decision"),
        ("fight", "Fight (page)", "link"),
        ("map", "Map (page)", "link"),
        ("reward", "Card reward / loot -> Card picks (page)", "link"),
        ("rooms", "Campfire, event, treasure, prompts (Rooms page)", "link"),
        ("menus", "Menus, Neow, game over", "rule"),
        ("unknown", "Unknown screen: save a screenshot, wait", "rule"),
    ], [
        ("look", "mouse", ""), ("mouse", "pause", "yes"), ("pause", "look", ""), ("mouse", "read", "no"),
        ("read", "bar", ""), ("bar", "same", ""), ("same", "stuck", "yes"), ("same", "which", "no"),
        ("which", "fight", ""), ("which", "map", ""), ("which", "reward", ""), ("which", "rooms", ""),
        ("which", "menus", ""), ("which", "unknown", ""),
    ]),
    ("Fight turn", [
        ("read", "Read the fight: HP, block, energy, hand, enemies' HP and intents", "start"),
        ("details", "Enemy names (hover once per fight), intents, statuses; unknown icons named from the monster data", "step"),
        ("text", "Card text: hover each new card; fixed up from the card list", "step"),
        ("sim", "Simulator: every play order scored (block first, kills, Powers, draw, Slippery, hurting cards)", "rule"),
        ("potion", "Potions held, and an elite, a boss, a full belt or a deadly hit? (belt read once per fight)", "decision"),
        ("usepot", "Offer the potions to the LLM; one planned next is used like a card", "act"),
        ("fits", "Plan for this turn still fits the hand?", "decision"),
        ("ask", "LLM plans the turn: hand with real text, enemies, relics, learned rules, simulator's top 4", "llm"),
        ("legal", "Legal play?", "decision"),
        ("again", "Block-only while nothing attacks: ask once more (second answer stands)", "llm"),
        ("simplay", "Simulator's best play (LLM gave no legal play twice)", "rule"),
        ("next", "Next card of the plan", "rule"),
        ("drag", "Drag the card to its target", "act"),
        ("played", "Did it play? (energy, hand or enemy HP changed)", "decision"),
        ("leave", "Leave that card out this turn (2 drops; 1 for cards with a condition)", "rule"),
    ], [
        ("read", "details", ""), ("details", "text", ""), ("text", "sim", ""), ("sim", "potion", ""),
        ("potion", "usepot", "yes"), ("potion", "fits", "no"), ("fits", "next", "yes"),
        ("fits", "ask", "no: new cards drawn, or block already covers the hit"), ("ask", "legal", ""),
        ("legal", "next", "yes"), ("legal", "again", "block-only, nothing attacking"), ("again", "next", ""),
        ("legal", "simplay", "no, twice"), ("simplay", "drag", ""), ("next", "drag", ""), ("drag", "played", ""),
        ("played", "read", "yes"), ("played", "leave", "no"), ("leave", "read", ""),
    ]),
    ("Card picks", [
        ("screen", "Card reward screen", "start"),
        ("offers", "Read the offers; card text again at 2x", "step"),
        ("score", "Rules score each card: tier, block per energy, build bonus", "rule"),
        ("ask", "LLM: overview + rules, committed build's guide, learned rules, deck, build progress, relics, offers", "llm"),
        ("build", "Build answer", "decision"),
        ("keep", "New build with no piece in the deck (counting this card): keep the old build or flexible", "rule"),
        ("stays", "Committed build has pieces: it stays", "rule"),
        ("commit", "Floor 4+ and the build has a piece: commit (sticks for the run)", "rule"),
        ("pick", "Pick", "decision"),
        ("skip", "Click Skip (the reward stays listed but is not reopened)", "act"),
        ("take", "Click the card; add it to the tracked deck", "act"),
    ], [
        ("screen", "offers", ""), ("offers", "score", ""), ("score", "ask", ""), ("ask", "build", ""),
        ("build", "keep", ""), ("build", "stays", ""), ("build", "commit", ""), ("ask", "pick", ""),
        ("pick", "skip", "skip"), ("pick", "take", "card"),
    ]),
    ("Map", [
        ("map", "Map screen", "start"),
        ("relics", "Read the relic bar if a relic was added", "step"),
        ("mode", "Mapping mode (dashboard)", "decision"),
        ("off", "Off: room by room; simulate HP and gold a few rooms ahead", "rule"),
        ("team", "Teammate vote seen within 15 s?", "decision"),
        ("vote", "Click the room they voted for", "act"),
        ("need", "Plan needed? New act; HP below 75% or 40%; after an elite; gold crossed 280; plan does not match", "decision"),
        ("readmap", "Scroll and read the whole map (from the bottom on a new act)", "step"),
        ("score", "List every route; score by the pathing guide; below 75% HP the nearest campfire first", "rule"),
        ("pickroute", "LLM picks from the best 5 (random mode: a random route)", "llm"),
        ("draw", "Draw the route in red (if switched on)", "act"),
        ("walk", "Find the map's scroll from the rooms on screen; click the next room", "act"),
        ("top", "No room left above?", "decision"),
        ("boss", "Click the boss above the top row", "act"),
    ], [
        ("map", "relics", ""), ("relics", "mode", ""), ("mode", "off", "off"), ("mode", "team", "teammates"),
        ("team", "vote", "yes"), ("team", "need", "no"), ("mode", "need", "plan / random"),
        ("need", "readmap", "yes"), ("need", "walk", "no"), ("readmap", "score", ""), ("score", "pickroute", ""),
        ("pickroute", "draw", ""), ("draw", "walk", ""), ("off", "top", ""), ("top", "boss", "yes"),
    ]),
    ("Rooms", [
        ("rooms", "Rooms and prompts", "start"),
        ("camp", "Campfire: HP below 75%?", "decision"),
        ("rest", "Rest", "act"),
        ("smith", "Smith: upgrade the card that helps most", "rule"),
        ("event", "Event: read title, story (re-read enlarged), options", "step"),
        ("eventllm", "LLM weighs costs against rewards", "llm"),
        ("chest", "Treasure: open the chest (recognised by its picture)", "act"),
        ("relic", "Hover each relic; LLM picks for the build", "llm"),
        ("pile", "Choose a card to put on top of your Draw Pile: LLM picks (dimmed card left out)", "llm"),
        ("deck", "Choose a card to Enchant / Transform: LLM picks, then the check mark", "llm"),
        ("hand", "Upgrade / discard / exhaust from hand: rules pick, confirm", "rule"),
        ("shop", "Shop: open the wares, hover relics and potions, LLM picks what to buy, check the gold after each", "llm"),
    ], [
        ("rooms", "camp", ""), ("camp", "rest", "yes"), ("camp", "smith", "no"), ("rooms", "event", ""),
        ("event", "eventllm", ""), ("rooms", "chest", ""), ("chest", "relic", ""), ("rooms", "pile", ""),
        ("rooms", "deck", ""), ("rooms", "hand", ""), ("rooms", "shop", ""),
    ]),
    ("Getting stuck", [
        ("check", "Same screen 90 s, or about to stop?", "decision"),
        ("ding", "Ding (once per stuck spell)", "act"),
        ("vision", "Vision LLM: screenshot + numbered list (texts, check mark, Proceed, Skip, End Turn, middle, Escape; never abandon or quit)", "llm"),
        ("press", "Press its choice", "act"),
        ("changed", "Screen changed?", "decision"),
        ("go", "Carry on", "step"),
        ("wait", "3 tries failed: wait another 90 s, or stop", "rule"),
        ("log", "logs/unstuck.jsonl + shots/stuck_*.png", "data"),
    ], [
        ("check", "ding", "yes"), ("ding", "vision", ""), ("vision", "press", ""), ("vision", "log", ""),
        ("press", "changed", ""), ("changed", "go", "yes"), ("changed", "vision", "no (up to 3)"),
        ("changed", "wait", "3 failed"),
    ]),
    ("End of a run", [
        ("over", "Game over or victory (or the next run starts unreviewed)", "start"),
        ("story", "Run story from the log: HP lost vs predicted, picks, build, campfires, events, the death", "step"),
        ("review", "LLM review: summary, mistakes, what worked, lessons", "llm"),
        ("lessons", "context/what_i_learned.md", "data"),
        ("merge", "LLM sorts lessons into the general rules and the build's own; wrong facts are corrected or dropped (rulecheck.py)", "llm"),
        ("rules", "context/learned_rules/ (15 per prompt: the committed build's first, then general)", "data"),
        ("new", "Continue; new run: starter deck, build flexible", "act"),
    ], [
        ("over", "story", ""), ("story", "review", ""), ("review", "lessons", ""), ("review", "merge", ""),
        ("merge", "rules", ""), ("over", "new", ""),
    ]),
]


def layers(nodes, edges):
    """Depth of each box: the longest-free BFS distance from the first box (back edges ignored)."""
    ids = [n[0] for n in nodes]
    depth = {ids[0]: 0}
    queue = [ids[0]]
    while queue:
        a = queue.pop(0)
        for f, t, _ in edges:
            if f == a and t not in depth:
                depth[t] = depth[a] + 1
                queue.append(t)
    for i in ids:  # anything unreachable goes at the end
        depth.setdefault(i, max(depth.values()) + 1)
    return depth


def page_xml(index, name, nodes, edges):
    depth = layers(nodes, edges)
    rows: dict[int, list] = {}
    for n in nodes:
        rows.setdefault(depth[n[0]], []).append(n)
    cells, pos = [], {}
    y = 40
    widest = max(sum(SIZE.get(k, (W, H))[0] + GAP_X for _, _, k in row) for row in rows.values())
    for d in sorted(rows):
        row = rows[d]
        total = sum(SIZE.get(k, (W, H))[0] + GAP_X for _, _, k in row) - GAP_X
        x = 40 + (widest - total) / 2
        tallest = 0
        for nid, label, kind in row:
            w, h = SIZE.get(kind, (W, H))
            pos[nid] = (x, y, w, h)
            cells.append(f'<mxCell id="{index}-{nid}" value="{escape(label, {chr(34): "&quot;"})}" style="{STYLE[kind]}" '
                         f'vertex="1" parent="1"><mxGeometry x="{x:.0f}" y="{y:.0f}" width="{w}" height="{h}" as="geometry"/></mxCell>')
            x += w + GAP_X
            tallest = max(tallest, h)
        y += tallest + GAP_Y
    for k, (f, t, label) in enumerate(edges):
        style = "edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;"
        if depth[t] <= depth[f]:
            style += "dashed=1;"  # a loop back
        cells.append(f'<mxCell id="{index}-e{k}" value="{escape(label, {chr(34): "&quot;"})}" style="{style}" edge="1" parent="1" '
                     f'source="{index}-{f}" target="{index}-{t}"><mxGeometry relative="1" as="geometry"/></mxCell>')
    body = "".join(cells)
    return (f'<diagram id="page{index}" name="{escape(name)}"><mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" '
            f'guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="0" pageScale="1" math="0" shadow="0">'
            f'<root><mxCell id="0"/><mxCell id="1" parent="0"/>{body}</root></mxGraphModel></diagram>')


def main():
    OUT.parent.mkdir(exist_ok=True)
    pages = "".join(page_xml(i, name, nodes, edges) for i, (name, nodes, edges) in enumerate(PAGES))
    OUT.write_text(f'<mxfile host="stsbot" agent="tools/make_drawio.py">{pages}</mxfile>\n', encoding="utf-8")
    print(f"wrote {OUT} ({len(PAGES)} pages)")


if __name__ == "__main__":
    main()
