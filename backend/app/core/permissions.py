"""Single Source of Truth cho danh mục Màn hình UI & Ma trận Quyền Xem/Thêm/Sửa/Xóa (RBAC)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.user import Permission, Role

CRUD_ACTIONS: tuple[tuple[str, str], ...] = (
    ("view", "Xem"),
    ("create", "Thêm"),
    ("update", "Sửa"),
    ("delete", "Xóa"),
)

SCREEN_REGISTRY: list[dict[str, str]] = [
    # Tổng quan
    {"key": "dashboard", "label": "Dashboard", "group": "Tổng quan", "href": "/"},
    # Hóa đơn & Thuế
    {"key": "einvoice.cockpit", "label": "Trạm Xuất HĐ Hàng Ngày", "group": "Hóa đơn & Thuế", "href": "/sales/daily-cockpit"},
    {"key": "einvoice.issue", "label": "Xuất Hóa Đơn ĐT", "group": "Hóa đơn & Thuế", "href": "/sales/invoices"},
    {"key": "einvoice.purchase", "label": "Hóa Đơn Mua Vào (CQT)", "group": "Hóa đơn & Thuế", "href": "/sales/purchase-invoices"},
    {"key": "einvoice.periods", "label": "Khóa kỳ kế toán", "group": "Hóa đơn & Thuế", "href": "/sales/accounting-periods"},
    # Đơn Hàng DMS
    {"key": "sales.orders", "label": "Đơn hàng DMS", "group": "Đơn Hàng DMS", "href": "/sales/orders"},
    {"key": "sales.stock_variance", "label": "Hàng Âm_Dương NVBH", "group": "Đơn Hàng DMS", "href": "/sales/stock-variance"},
    {"key": "sales.summary", "label": "Tổng hợp đơn hàng", "group": "Đơn Hàng DMS", "href": "/sales/summary"},
    {"key": "sales.returns", "label": "Trả hàng", "group": "Đơn Hàng DMS", "href": "/sales/returns"},
    # Kho & Điều phối
    {"key": "warehouse.delivery_orders", "label": "Lệnh Giao Hàng (DO)", "group": "Kho & Điều phối", "href": "/warehouse/delivery-orders"},
    {"key": "warehouse.delivery_queue", "label": "Hàng chờ xuất kho", "group": "Kho & Điều phối", "href": "/warehouse/delivery-queue"},
    {"key": "warehouse.inventory", "label": "Tồn kho & FEFO / Vị trí", "group": "Kho & Điều phối", "href": "/warehouse/inventory"},
    {"key": "warehouse.import", "label": "Nhập kho (Lô & HSD)", "group": "Kho & Điều phối", "href": "/warehouse/import"},
    # Công nợ & Tài chính
    {"key": "finance.debts", "label": "Công nợ NV & Khách hàng", "group": "Công nợ & Tài chính", "href": "/finance/debts"},
    {"key": "finance.debt_transfers", "label": "Chuyển & Duyệt công nợ", "group": "Công nợ & Tài chính", "href": "/admin/debt-transfers"},
    # Sản phẩm
    {"key": "products.invoice", "label": "Sản phẩm XHĐ", "group": "Sản phẩm", "href": "/products/invoice-products"},
    {"key": "products.cqt", "label": "Sản phẩm CQT", "group": "Sản phẩm", "href": "/products"},
    {"key": "products.dms", "label": "Sản phẩm DMS", "group": "Sản phẩm", "href": "/products/company-management"},
    {"key": "products.dms_non_invoice", "label": "Sản phẩm DMS không XHĐ", "group": "Sản phẩm", "href": "/products/dms-non-invoice"},
    {"key": "products.suppliers", "label": "Từ điển Nhà cung cấp", "group": "Sản phẩm", "href": "/products/suppliers"},
    # Khách hàng
    {"key": "customers.list", "label": "Khách hàng", "group": "Khách hàng", "href": "/customers"},
    {"key": "customers.stores", "label": "Cửa hàng", "group": "Khách hàng", "href": "/customers/stores"},
    {"key": "customers.companies", "label": "Công ty quản lý", "group": "Khách hàng", "href": "/customers/companies"},
    # Nhân viên & Hệ thống
    {"key": "employees.list", "label": "Nhân viên", "group": "Nhân viên & Hệ thống", "href": "/employees"},
    {"key": "admin.system_config", "label": "Cấu hình Hệ thống", "group": "Nhân viên & Hệ thống", "href": "/sales/supplier-configs"},
    {"key": "admin.roles", "label": "Phân quyền Nhóm NV", "group": "Nhân viên & Hệ thống", "href": "/admin/roles"},
]

ALL_PERMISSION_CODES: list[str] = [
    f"{screen['key']}.{action}"
    for screen in SCREEN_REGISTRY
    for action, _ in CRUD_ACTIONS
]

ALL_PERMISSION_CODE_SET: set[str] = set(ALL_PERMISSION_CODES)


def _expand_screens(screen_keys: list[str], actions: tuple[str, ...] = ("view", "create", "update", "delete")) -> list[str]:
    return [f"{sk}.{act}" for sk in screen_keys for act in actions]


DEFAULT_ROLE_PRESETS: dict[str, dict[str, Any]] = {
    "admin": {
        "description": "Quản trị viên — Toàn quyền hệ thống",
        "is_system": True,
        "permissions": ALL_PERMISSION_CODES,
    },
    "accountant": {
        "description": "Kế toán — Hóa đơn ĐT, CQT, Công nợ, Khóa kỳ & Danh mục",
        "is_system": True,
        "permissions": (
            _expand_screens(
                [
                    "dashboard",
                    "einvoice.cockpit",
                    "einvoice.issue",
                    "einvoice.purchase",
                    "einvoice.periods",
                    "sales.orders",
                    "sales.stock_variance",
                    "sales.summary",
                    "sales.returns",
                    "finance.debts",
                    "finance.debt_transfers",
                    "products.invoice",
                    "products.cqt",
                    "products.dms",
                    "products.dms_non_invoice",
                    "products.suppliers",
                    "customers.list",
                    "customers.stores",
                    "customers.companies",
                ],
                ("view", "create", "update", "delete"),
            )
            + _expand_screens(
                [
                    "warehouse.delivery_orders",
                    "warehouse.delivery_queue",
                    "warehouse.inventory",
                    "warehouse.import",
                    "employees.list",
                ],
                ("view",),
            )
        ),
    },
    "sales": {
        "description": "Nhân viên bán hàng (NVBH) — Bấm đơn, theo dõi đơn hàng & hàng Âm_Dương",
        "is_system": True,
        "permissions": (
            _expand_screens(["sales.orders"], ("view", "create", "update"))
            + _expand_screens(
                ["dashboard", "sales.stock_variance", "sales.summary", "sales.returns", "customers.list", "customers.stores"],
                ("view",),
            )
        ),
    },
    "warehouse": {
        "description": "Thủ kho — Quản lý DO, xuất kho, tồn kho & nhập kho",
        "is_system": True,
        "permissions": (
            _expand_screens(
                [
                    "warehouse.delivery_orders",
                    "warehouse.delivery_queue",
                    "warehouse.inventory",
                    "warehouse.import",
                ],
                ("view", "create", "update"),
            )
            + _expand_screens(["dashboard", "sales.orders", "sales.returns"], ("view",))
        ),
    },
    "delivery": {
        "description": "Nhân viên giao nhận (NVGH) — Xem & cập nhật Lệnh Giao Hàng (DO)",
        "is_system": True,
        "permissions": (
            _expand_screens(["warehouse.delivery_orders"], ("view", "update"))
            + _expand_screens(["dashboard", "sales.orders", "finance.debts"], ("view",))
        ),
    },
}


def ensure_permissions_seeded(db: Session) -> dict[str, Permission]:
    """Đảm bảo toàn bộ quyền <screen_key>.<action> đã tồn tại trong bảng permissions."""
    existing_rows = db.scalars(select(Permission)).all()
    by_code: dict[str, Permission] = {p.code: p for p in existing_rows}
    created = False
    for screen in SCREEN_REGISTRY:
        for action, action_label in CRUD_ACTIONS:
            code = f"{screen['key']}.{action}"
            if code not in by_code:
                perm = Permission(
                    code=code,
                    description=f"{action_label} — {screen['group']} / {screen['label']}",
                )
                db.add(perm)
                by_code[code] = perm
                created = True
    if created:
        db.flush()
    return by_code


def ensure_default_roles_seeded(db: Session) -> None:
    """Seed các nhóm nhân viên hệ thống mặc định nếu chưa có; chỉ gán quyền mặc định cho role chưa có quyền nào."""
    perm_by_code = ensure_permissions_seeded(db)
    existing_roles = db.scalars(
        select(Role).options(selectinload(Role.permissions)).where(Role.distributor_id.is_(None))
    ).all()
    by_name_lower = {(r.name or "").strip().lower(): r for r in existing_roles}
    changed = False

    for role_name, preset in DEFAULT_ROLE_PRESETS.items():
        role = by_name_lower.get(role_name.lower())
        if role is None:
            role = Role(
                name=role_name,
                description=preset["description"],
                distributor_id=None,
                is_system=bool(preset.get("is_system", False)),
            )
            role.permissions = [
                perm_by_code[c] for c in preset["permissions"] if c in perm_by_code
            ]
            db.add(role)
            changed = True
        else:
            if preset.get("is_system") and not getattr(role, "is_system", False):
                role.is_system = True
                changed = True
            # Chỉ tự gán quyền mặc định nếu role chưa được gán quyền nào
            if not role.permissions:
                role.permissions = [
                    perm_by_code[c] for c in preset["permissions"] if c in perm_by_code
                ]
                changed = True
    if changed:
        db.commit()


def get_screen_registry_payload() -> list[dict[str, Any]]:
    return [
        {
            "key": s["key"],
            "label": s["label"],
            "group": s["group"],
            "href": s["href"],
            "actions": [
                {"action": act, "label": lbl, "code": f"{s['key']}.{act}"}
                for act, lbl in CRUD_ACTIONS
            ],
        }
        for s in SCREEN_REGISTRY
    ]
