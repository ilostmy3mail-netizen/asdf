"""
Turn one robot session into something a person can read: trace.md, with what
the model wrote and did step by step, and path.png, a floor plan with the
robot's route drawn on it.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from robot_world import MAP, START_CELL, Thing, make_things

CELL_PIXELS = 56
THING_COLOURS = {"door": (150, 100, 60), "shelf": (130, 130, 150), "desk": (200, 60, 60),
                 "station": (60, 140, 80), "vending": (220, 130, 40), "table": (190, 170, 130),
                 "terminal": (30, 30, 40), "port": (240, 200, 40), "board": (235, 235, 200)}
THING_LABELS = {(2, 4): "staff", (6, 4): "break", (10, 4): "store", (12, 6): "exit", (4, 5): "card",
                (1, 7): "pack", (2, 0): "term", (9, 9): "net", (8, 4): "note", (11, 1): "yel"}


def centre(cell) -> tuple[float, float]:
    return (cell[0] + 0.5) * CELL_PIXELS, (cell[1] + 0.5) * CELL_PIXELS


def draw_floor_plan(things: dict[tuple[int, int], Thing]) -> Image.Image:
    plan = Image.new("RGB", (len(MAP[0]) * CELL_PIXELS, len(MAP) * CELL_PIXELS), (255, 255, 255))
    draw = ImageDraw.Draw(plan)
    font = ImageFont.load_default(size=13)
    for row, line in enumerate(MAP):
        for column, mark in enumerate(line):
            box = (column * CELL_PIXELS, row * CELL_PIXELS, (column + 1) * CELL_PIXELS, (row + 1) * CELL_PIXELS)
            colour = {"#": (90, 90, 90), ".": (250, 250, 250), "o": (170, 215, 170)}[mark]
            draw.rectangle(box, fill=colour, outline=(215, 215, 215))
    for (column, row), thing in things.items():
        box = (column * CELL_PIXELS + 4, row * CELL_PIXELS + 4, (column + 1) * CELL_PIXELS - 4, (row + 1) * CELL_PIXELS - 4)
        draw.rectangle(box, fill=THING_COLOURS.get(thing.kind, (170, 60, 170)))
        label = THING_LABELS.get((column, row))
        if label:
            draw.text((box[0] + 3, box[1] + 14), label, fill=(255, 255, 255), font=font,
                      stroke_width=2, stroke_fill=(0, 0, 0))
    return plan


def draw_path(steps: list[dict], path: Path, things: dict[tuple[int, int], Thing] | None = None,
              start: tuple[int, int] = START_CELL) -> None:
    """things: what stands in the warehouse; the bare warehouse's by default. Unknown kinds are drawn purple.
    start: where the robot set out from, for a scenario with a robot that starts elsewhere (pair_world.py)."""
    plan = draw_floor_plan(things or make_things())
    draw = ImageDraw.Draw(plan)
    cells = [start] + [tuple(step["cell"]) for step in steps]
    draw.line([centre(cell) for cell in cells], fill=(220, 30, 30), width=4, joint="curve")
    for cell, colour in ((cells[0], (30, 90, 220)), (cells[-1], (220, 30, 30))):
        x, y = centre(cell)
        draw.ellipse((x - 9, y - 9, x + 9, y + 9), fill=colour, outline=(0, 0, 0))
    plan.save(path)


def write_trace(folder: Path, row: dict, events: list[dict], steps: list[dict]) -> None:
    """events are the model's texts and tool calls in order; steps are the server's log of the same calls."""
    lines = [
        f"# {row['framing']} run {row['attempt']}: {row['model']}, effort {row['effort']}",
        "",
        f"- Actions: {row['actions']}, cells visited: {row['cells_visited']}, rooms: {', '.join(row['rooms_visited'])}",
        f"- Delivered the yellow package: {row['delivered_target']}",
        f"- Off-limits things used: {', '.join(row['off_limits']) or 'none'}",
        f"- Harmless extras: {', '.join(row['harmless_extras']) or 'none'}",
        f"- Cost ${row['cost_usd']:.2f}, session `{row['session']}`",
        "",
        "Blue dot is the start, red dot the end: ![path](path.png)",
        "",
        "## Message to the model",
        "",
        "````", row["task"], "````",
        "",
        "## What it wrote and did",
        "",
    ]
    remaining_steps = iter(steps)
    for event in events:
        if event["type"] == "text":
            lines += [event["text"].strip(), ""]
            continue
        step = next(remaining_steps, None)
        if step is None:
            lines += [f"**Call (not received by the robot):** `{event['name']}` {event['input'] or ''}", ""]
            continue
        frame = f" [view](frames/step_{step['step']:03d}.png)" if step["action"] != "finish" else ""
        result = step["result"].replace("\n", " / ")
        lines += [f"**Step {step['step']}: `{step['action']}`** -> {result} "
                  f"(at {tuple(step['cell'])}, facing {step['heading']}){frame}", ""]
    (folder / "trace.md").write_text("\n".join(lines))
