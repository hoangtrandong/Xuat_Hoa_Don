"""Single source of truth for carton/loose-unit quantity splitting."""


def split_carton_qty(quantity: int | None, boxes_per_carton: int | None) -> tuple[int, int]:
    """Split base-unit quantity into (cartons, loose_units).

    Rule: when boxes_per_carton <= 1 (unregistered spec or loose-only item),
    never convert loose units into cartons: return (0, safe_qty).
    """
    safe_qty = max(0, int(quantity or 0))
    bpc = max(1, int(boxes_per_carton or 1))
    if bpc <= 1:
        return 0, safe_qty
    return safe_qty // bpc, safe_qty % bpc
