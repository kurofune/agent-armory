"""20_arch: Radial voussoir arch and crowning cornice spanning the piers."""
import lines


def build(ctx):
    col = ctx.part
    kit = ctx.kit
    y0, y1 = lines.PIER_Y
    kit.add_arch_voussoirs(
        col,
        "gate_arch",
        center_u=0.0,
        spring_z=lines.SPRING_Z,
        inner_radius=lines.HALF_OPENING,
        arch_thick=lines.ARCH_THICK,
        span_min=y0,
        span_max=y1,
        axis="Y",
        mat_name="arch_trim",
        voussoirs=7,
        pointed=0.0,
        keystone_proud=0.03,
        bevel=0.012,
    )
    kit.add_box(
        col,
        "crown_cornice",
        (-lines.PIER_OUTER_X, y0, lines.SPRING_Z + lines.HALF_OPENING + lines.ARCH_THICK - 0.12),
        (lines.PIER_OUTER_X, y1, lines.CROWN_TOP_Z),
        "arch_trim",
        bevel=0.015,
    )
