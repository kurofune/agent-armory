"""10_base: Grounded threshold slab and two flanking piers."""
import lines


def build(ctx):
    col = ctx.part
    kit = ctx.kit
    y0, y1 = lines.PIER_Y
    kit.add_box(col, "threshold_slab", (-lines.PIER_OUTER_X, y0, 0.0), (lines.PIER_OUTER_X, y1, lines.DECK_TOP_Z), "base_stone", bevel=0.015)
    kit.add_box(col, "pier_west", (-lines.PIER_OUTER_X, y0, lines.DECK_TOP_Z), (-lines.HALF_OPENING, y1, lines.SPRING_Z), "base_stone", bevel=0.015)
    kit.add_box(col, "pier_east", (lines.HALF_OPENING, y0, lines.DECK_TOP_Z), (lines.PIER_OUTER_X, y1, lines.SPRING_Z), "base_stone", bevel=0.015)
