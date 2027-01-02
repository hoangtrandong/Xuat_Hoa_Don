from datetime import datetime, date
from sqlalchemy import String, DateTime, Date, ForeignKey, Integer, Float, Numeric, Text, CheckConstraint, JSON, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing import List

from app.core.database import Base
from app.core.quantity import split_carton_qty


class Warehouse(Base):
    __tablename__ = "warehouses"
    __table_args__ = (
        UniqueConstraint("distributor_id", "code", name="uq_warehouses_dist_code"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    code: Mapped[str] = mapped_column(String(10), index=True)
    name: Mapped[str] = mapped_column(String(120))
    location: Mapped[str] = mapped_column(String(200))
    manager: Mapped[str | None] = mapped_column(String(120))

    transactions: Mapped[List["InventoryTransaction"]] = relationship(back_populates="warehouse")
    locations: Mapped[List["WarehouseLocation"]] = relationship(back_populates="warehouse", cascade="all, delete-orphan")


class WarehouseLocation(Base):
    __tablename__ = "warehouse_locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str | None] = mapped_column(String(120))
    is_active: Mapped[bool] = mapped_column(default=True)

    warehouse: Mapped["Warehouse"] = relationship(back_populates="locations")
    lots: Mapped[List["InventoryLot"]] = relationship(back_populates="location")


class InventoryTransaction(Base):
    """Ledger ghi nhận mọi biến động tồn kho (double-entry style, 1 row = 1 biến động)."""
    __tablename__ = "inventory_transactions"
    __table_args__ = (CheckConstraint("quantity != 0", name="ck_txn_qty_nonzero"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    type: Mapped[str] = mapped_column(String(30))  # OPENING | IN | OUT | ADJUST | LOCATION_TRANSFER_*
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("distributor_products.id"))
    invoice_product_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoice_products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer)  # + nhập / - xuất
    unit_cost: Mapped[float | None] = mapped_column(Numeric(14, 2))
    ref_type: Mapped[str | None] = mapped_column(String(30))  # PO | SO | ADJ | OPENING | LOCATION_TRANSFER
    ref_code: Mapped[str | None] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    document_date: Mapped[datetime | None] = mapped_column(DateTime)
    lot_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_lots.id"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("warehouse_locations.id"))
    expiry_date: Mapped[datetime | None] = mapped_column(DateTime)

    warehouse: Mapped["Warehouse"] = relationship(back_populates="transactions")
    product: Mapped["DistributorProduct"] = relationship()
    lot: Mapped["InventoryLot | None"] = relationship(back_populates="transactions")
    location: Mapped["WarehouseLocation | None"] = relationship()


class InventoryLot(Base):
    __tablename__ = "inventory_lots"
    __table_args__ = (
        CheckConstraint("quantity_on_hand >= 0", name="ck_inventory_lot_qty_nonnegative"),
        CheckConstraint(
            "locked_quantity >= 0 AND locked_quantity <= quantity_on_hand",
            name="ck_inventory_lot_locked_qty",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="CASCADE"), index=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("warehouse_locations.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("distributor_products.id"), index=True)
    invoice_product_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoice_products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Stock is identified by product, warehouse location, and expiry date.
    lot_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    expiry_date: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    quantity_on_hand: Mapped[int] = mapped_column(Integer, default=0)
    locked_quantity: Mapped[int] = mapped_column(Integer, default=0)
    unit_cost: Mapped[float | None] = mapped_column(Numeric(14, 2))

    warehouse: Mapped["Warehouse"] = relationship()
    location: Mapped["WarehouseLocation | None"] = relationship(back_populates="lots")
    product: Mapped["DistributorProduct"] = relationship()
    transactions: Mapped[List["InventoryTransaction"]] = relationship(back_populates="lot")


class SupplierGoodsDiscrepancy(Base):
    __tablename__ = "supplier_goods_discrepancies"
    __table_args__ = (
        CheckConstraint("document_quantity > 0", name="ck_supplier_discrepancy_document_qty"),
        CheckConstraint("actual_quantity >= 0", name="ck_supplier_discrepancy_actual_qty"),
        CheckConstraint("quantity > 0", name="ck_supplier_discrepancy_qty"),
        CheckConstraint("type IN ('SHORTAGE', 'EXCESS')", name="ck_supplier_discrepancy_type"),
        CheckConstraint(
            "(type = 'SHORTAGE' AND actual_quantity < document_quantity "
            "AND quantity = document_quantity - actual_quantity) OR "
            "(type = 'EXCESS' AND actual_quantity > document_quantity "
            "AND quantity = actual_quantity - document_quantity)",
            name="ck_supplier_discrepancy_difference",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("distributor_products.id"), index=True)
    type: Mapped[str] = mapped_column(String(10), index=True)
    document_quantity: Mapped[int] = mapped_column(Integer)
    actual_quantity: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    lot_number: Mapped[str | None] = mapped_column(String(80))
    expiry_date: Mapped[datetime | None] = mapped_column(DateTime)
    invoice_number: Mapped[str | None] = mapped_column(String(120), index=True)
    ref_code: Mapped[str | None] = mapped_column(String(40))
    document_date: Mapped[datetime | None] = mapped_column(DateTime)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    status: Mapped[str] = mapped_column(String(15), default="OPEN", index=True)

    warehouse: Mapped["Warehouse"] = relationship()
    product: Mapped["DistributorProduct"] = relationship()
    sources: Mapped[List["SupplierGoodsDiscrepancySource"]] = relationship(
        back_populates="discrepancy", cascade="all, delete-orphan"
    )
    shortage_offsets: Mapped[List["SupplierGoodsDiscrepancyOffset"]] = relationship(
        back_populates="shortage", foreign_keys="SupplierGoodsDiscrepancyOffset.shortage_id"
    )
    excess_offsets: Mapped[List["SupplierGoodsDiscrepancyOffset"]] = relationship(
        back_populates="excess", foreign_keys="SupplierGoodsDiscrepancyOffset.excess_id"
    )


class SupplierGoodsDiscrepancySource(Base):
    __tablename__ = "supplier_goods_discrepancy_sources"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_supplier_discrepancy_source_qty"),
        CheckConstraint("released_quantity >= 0 AND released_quantity <= quantity",
                        name="ck_supplier_discrepancy_source_released_qty"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    discrepancy_id: Mapped[int] = mapped_column(
        ForeignKey("supplier_goods_discrepancies.id", ondelete="CASCADE"), index=True
    )
    lot_id: Mapped[int] = mapped_column(ForeignKey("inventory_lots.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    released_quantity: Mapped[int] = mapped_column(Integer, default=0)

    discrepancy: Mapped["SupplierGoodsDiscrepancy"] = relationship(back_populates="sources")
    lot: Mapped["InventoryLot"] = relationship()


class SupplierGoodsDiscrepancyOffset(Base):
    __tablename__ = "supplier_goods_discrepancy_offsets"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_supplier_discrepancy_offset_qty"),
        CheckConstraint("shortage_id != excess_id", name="ck_supplier_discrepancy_offset_distinct"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    shortage_id: Mapped[int] = mapped_column(
        ForeignKey("supplier_goods_discrepancies.id", ondelete="CASCADE"), index=True
    )
    excess_id: Mapped[int] = mapped_column(
        ForeignKey("supplier_goods_discrepancies.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    shortage: Mapped["SupplierGoodsDiscrepancy"] = relationship(
        back_populates="shortage_offsets", foreign_keys=[shortage_id]
    )
    excess: Mapped["SupplierGoodsDiscrepancy"] = relationship(
        back_populates="excess_offsets", foreign_keys=[excess_id]
    )


class InventoryTransfer(Base):
    __tablename__ = "inventory_transfers"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    status: Mapped[str] = mapped_column(String(15), default="DRAFT", index=True)
    note: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)

    items: Mapped[List["InventoryTransferItem"]] = relationship(
        back_populates="transfer", cascade="all, delete-orphan"
    )


class InventoryTransferItem(Base):
    __tablename__ = "inventory_transfer_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_transfer_item_qty_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("inventory_transfers.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("distributor_products.id"))
    lot_id: Mapped[int] = mapped_column(ForeignKey("inventory_lots.id"))
    source_location_id: Mapped[int] = mapped_column(ForeignKey("warehouse_locations.id"))
    destination_location_id: Mapped[int] = mapped_column(ForeignKey("warehouse_locations.id"))
    quantity: Mapped[int] = mapped_column(Integer)

    transfer: Mapped["InventoryTransfer"] = relationship(back_populates="items")
    lot: Mapped["InventoryLot"] = relationship()


class Vehicle(Base):
    """Master list of delivery vehicles (trucks, cold vans, motorbikes)."""
    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    plate_number: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    vehicle_type: Mapped[str] = mapped_column(String(20), default="STANDARD")  # STANDARD | COLD | MOTORBIKE
    max_weight_kg: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    max_volume_m3: Mapped[float | None] = mapped_column(Numeric(10, 3), nullable=True)
    default_driver_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(default=True, index=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    default_driver: Mapped["Employee | None"] = relationship()


class DeliveryRequest(Base):
    """Warehouse delivery request; stock is consumed only on completion."""
    __tablename__ = "delivery_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    vehicle_id: Mapped[int | None] = mapped_column(
        ForeignKey("vehicles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    driver_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    route_code: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    planned_weight_kg: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    status: Mapped[str] = mapped_column(String(15), default="DRAFT", index=True)
    note: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[str | None] = mapped_column(String(120))
    approved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    received_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    settled_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    settlement_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    warehouse: Mapped["Warehouse"] = relationship()
    vehicle: Mapped["Vehicle | None"] = relationship()
    driver: Mapped["Employee | None"] = relationship()
    items: Mapped[List["DeliveryRequestItem"]] = relationship(
        back_populates="request", cascade="all, delete-orphan"
    )
    employee_summaries: Mapped[List["DeliveryRequestEmployeeSummary"]] = relationship(
        back_populates="request", cascade="all, delete-orphan"
    )
    orders: Mapped[List["DeliveryRequestOrder"]] = relationship(
        back_populates="request", cascade="all, delete-orphan"
    )

    @property
    def vehicle_code(self) -> str | None:
        return self.vehicle.code if self.vehicle else None

    @property
    def vehicle_plate_number(self) -> str | None:
        return self.vehicle.plate_number if self.vehicle else None

    @property
    def driver_code(self) -> str | None:
        return self.driver.code if self.driver else None

    @property
    def driver_name(self) -> str | None:
        return self.driver.name if self.driver else None


class DeliveryRequestItem(Base):
    __tablename__ = "delivery_request_items"
    __table_args__ = (CheckConstraint("quantity >= 0", name="ck_delivery_item_qty_nonnegative"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("delivery_requests.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("distributor_products.id"))
    invoice_product_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoice_products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer)
    requested_quantity_raw: Mapped[str | None] = mapped_column(String(40), nullable=True)
    employee_allocations: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    borrowed_employee_offsets: Mapped[list | None] = mapped_column(JSON, nullable=True)
    planned_allocations: Mapped[list | None] = mapped_column(JSON, nullable=True)

    request: Mapped["DeliveryRequest"] = relationship(back_populates="items")
    product: Mapped["DistributorProduct"] = relationship()
    allocations: Mapped[List["DeliveryAllocation"]] = relationship(
        back_populates="item", cascade="all, delete-orphan", order_by="DeliveryAllocation.allocation_sequence"
    )

    @property
    def sku(self) -> str:
        return self.product.npp_code

    @property
    def product_name(self) -> str:
        return self.product.npp_name

    @property
    def unit_name(self) -> str | None:
        return getattr(self, "_resolved_unit_name", None)

    @property
    def boxes_per_carton(self) -> int:
        resolved = getattr(self, "_resolved_boxes_per_carton", None)
        if resolved is not None:
            return max(1, int(resolved))
        return 1

    @property
    def cartons(self) -> int:
        return split_carton_qty(self.quantity, self.boxes_per_carton)[0]

    @property
    def loose_boxes(self) -> int:
        return split_carton_qty(self.quantity, self.boxes_per_carton)[1]


class DeliveryAllocation(Base):

    """A quantity reserved from one exact lot and warehouse location."""
    __tablename__ = "delivery_allocations"
    __table_args__ = (
        CheckConstraint("allocated_quantity > 0", name="ck_delivery_allocation_qty_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("delivery_request_items.id", ondelete="CASCADE"))
    allocated_quantity: Mapped[int] = mapped_column(Integer)
    allocation_sequence: Mapped[int] = mapped_column(Integer, default=1)
    allocation_strategy: Mapped[str] = mapped_column(String(30), default="DETERMINISTIC_STOCK")
    lot_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_lots.id"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("warehouse_locations.id"))
    expiry_date: Mapped[datetime | None] = mapped_column(DateTime)

    item: Mapped["DeliveryRequestItem"] = relationship(back_populates="allocations")
    lot: Mapped["InventoryLot | None"] = relationship()
    location: Mapped["WarehouseLocation | None"] = relationship()

    @property
    def location_code(self) -> str | None:
        return self.location.code if self.location else None

    @property
    def lot_number(self) -> str | None:
        return self.lot.lot_number if self.lot else None


class DeliveryRequestEmployeeSummary(Base):
    __tablename__ = "delivery_request_employee_summaries"

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_request_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_requests.id", ondelete="CASCADE"), index=True
    )
    employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    employee_code: Mapped[str] = mapped_column(String(30))
    employee_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    column_key: Mapped[str | None] = mapped_column(String(20), nullable=True)
    weight_ton: Mapped[float] = mapped_column(Numeric(12, 5), default=0)
    order_count: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    request: Mapped["DeliveryRequest"] = relationship(back_populates="employee_summaries")
    employee: Mapped["Employee | None"] = relationship()


class DeliveryRequestOrder(Base):
    """Detailed individual sales order allocated to a delivery request and employee."""
    __tablename__ = "delivery_request_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_request_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_requests.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)  # SALES_ORDER | VINAMILK | KIOTVIET | EXCEL
    source_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    store_id: Mapped[int | None] = mapped_column(
        ForeignKey("stores.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    order_number: Mapped[str] = mapped_column(String(120), index=True)
    employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    employee_code: Mapped[str] = mapped_column(String(30), index=True)
    employee_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    customer_code: Mapped[str | None] = mapped_column(String(120), index=True)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    returned_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    net_amount: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(30), default="PENDING", index=True)  # PENDING | DELIVERED | PARTIAL_DELIVERED | RETURNED_ALL
    payment_status: Mapped[str] = mapped_column(String(30), default="UNPAID", index=True)  # UNPAID | PAID_BANK | PAID_CASH | TRANSFERRED_DEBT | RETURNED
    payment_method: Mapped[str | None] = mapped_column(String(30), nullable=True)  # BANK | CASH | DEBT | RETURN
    bank_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pod_image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pod_signature_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pod_gps_lat: Mapped[float | None] = mapped_column(nullable=True)
    pod_gps_lng: Mapped[float | None] = mapped_column(nullable=True)
    pod_captured_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    einvoice_status: Mapped[str] = mapped_column(String(30), default="NOT_ISSUED", index=True)  # NOT_ISSUED | ISSUED | ADJUSTMENT_REQUIRED | ADJUSTED
    issued_invoice_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    request: Mapped["DeliveryRequest"] = relationship(back_populates="orders")
    employee: Mapped["Employee | None"] = relationship()
    order_items: Mapped[List["DeliveryRequestOrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )


class DeliveryRequestOrderItem(Base):
    """Per-SKU ordered/delivered/returned breakdown for an order inside a delivery trip."""
    __tablename__ = "delivery_request_order_items"
    __table_args__ = (
        CheckConstraint("ordered_qty > 0", name="ck_droi_ordered_qty_pos"),
        CheckConstraint("delivered_qty >= 0", name="ck_droi_delivered_qty_nonneg"),
        CheckConstraint("returned_qty >= 0", name="ck_droi_returned_qty_nonneg"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_request_order_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_request_orders.id", ondelete="CASCADE"), index=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("distributor_products.id"), index=True)
    ordered_qty: Mapped[int] = mapped_column(Integer)
    delivered_qty: Mapped[int] = mapped_column(Integer, default=0)
    returned_qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    discount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    vat_rate: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    line_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)

    order: Mapped["DeliveryRequestOrder"] = relationship(back_populates="order_items")
    product: Mapped["DistributorProduct"] = relationship()


class DeliveryOrder(Base):
    """Lệnh Giao Hàng (DO) - chứng từ thực thi giao nhận tại điểm bán (hỗ trợ ghép DO Tổng theo Cửa hàng & tách DO)."""
    __tablename__ = "delivery_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    is_master: Mapped[bool] = mapped_column(default=False, index=True)
    store_id: Mapped[int | None] = mapped_column(ForeignKey("stores.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_code: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    customer_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True)
    employee_code: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    employee_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sales_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True)
    sales_employee_code: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    sales_employee_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    delivery_request_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_requests.id", ondelete="SET NULL"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default="DRAFT", index=True)  # DRAFT | ASSIGNED | IN_TRANSIT | DELIVERED | PARTIAL_DELIVERED | FAILED | CANCELLED | OFFSET
    variance_type: Mapped[str] = mapped_column(String(30), default="NORMAL", server_default="NORMAL", index=True)  # NORMAL | NEGATIVE_HOLD (Âm kho - Chờ giao) | POSITIVE_ADVANCE (Xuất Dương kho) | POSITIVE_OFFSET (Đã bù Dương kho)
    approval_status: Mapped[str] = mapped_column(String(30), default="APPROVED", server_default="APPROVED", index=True)  # APPROVED | PENDING_APPROVAL | REJECTED
    offset_target_do_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_orders.id", ondelete="SET NULL"), nullable=True, index=True)
    total_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    total_qty: Mapped[int] = mapped_column(Integer, default=0)
    order_count: Mapped[int] = mapped_column(Integer, default=1)
    planned_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pod_image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    fail_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    store: Mapped["Store | None"] = relationship()
    employee: Mapped["Employee | None"] = relationship(foreign_keys=[employee_id])
    sales_employee: Mapped["Employee | None"] = relationship(foreign_keys=[sales_employee_id])
    delivery_request: Mapped["DeliveryRequest | None"] = relationship()
    sources: Mapped[List["DeliveryOrderSource"]] = relationship(
        back_populates="delivery_order", cascade="all, delete-orphan"
    )
    items: Mapped[List["DeliveryOrderItem"]] = relationship(
        back_populates="delivery_order", cascade="all, delete-orphan"
    )

    @property
    def delivery_request_code(self) -> str | None:
        return self.delivery_request.code if self.delivery_request else None

    @property
    def delivery_request_status(self) -> str | None:
        return self.delivery_request.status if self.delivery_request else None

    @property
    def store_code(self) -> str | None:
        return self.store.code if self.store else None

    @property
    def store_name(self) -> str | None:
        return self.store.name if self.store else None

    @property
    def store_route(self) -> str | None:
        return self.store.route if self.store else None

    @property
    def store_phone(self) -> str | None:
        return self.store.phone if self.store else None

    @property
    def suppliers(self) -> list[str]:
        seen: list[str] = []
        for it in (self.items or []):
            sup = (it.product.supplier or "").strip() if it.product else ""
            if sup and sup not in seen:
                seen.append(sup)
        return seen


class DeliveryOrderSource(Base):
    """Đơn hàng con (SO / DMS) nằm trong một Lệnh Giao Hàng (DO hoặc DO Tổng)."""
    __tablename__ = "delivery_order_sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_order_id: Mapped[int] = mapped_column(ForeignKey("delivery_orders.id", ondelete="CASCADE"), index=True)
    order_number: Mapped[str] = mapped_column(String(120), index=True)
    delivery_request_order_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_request_orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    customer_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    total_qty: Mapped[int] = mapped_column(Integer, default=0)

    delivery_order: Mapped["DeliveryOrder"] = relationship(back_populates="sources")


class DeliveryOrderItem(Base):
    """Chi tiết hàng hóa trên một Lệnh Giao Hàng (hỗ trợ tách DO & gộp SKU khi in phiếu giao)."""
    __tablename__ = "delivery_order_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_do_item_qty_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_order_id: Mapped[int] = mapped_column(ForeignKey("delivery_orders.id", ondelete="CASCADE"), index=True)
    source_order_number: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    source_order_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("vinamilk_order_snapshots.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("distributor_products.id"), index=True)
    sku: Mapped[str] = mapped_column(String(60))
    product_name: Mapped[str] = mapped_column(String(255))
    boxes_per_carton: Mapped[int] = mapped_column(Integer, default=1)
    sale_qty: Mapped[int] = mapped_column(Integer, default=0)
    promo_qty: Mapped[int] = mapped_column(Integer, default=0)
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    discount_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)

    delivery_order: Mapped["DeliveryOrder"] = relationship(back_populates="items")
    product: Mapped["DistributorProduct"] = relationship()

    @property
    def invoice_product_code(self) -> str | None:
        override = getattr(self, "_resolved_invoice_product_code", None)
        if override:
            return override
        inv_p = getattr(self.product, "invoice_product", None) if self.product else None
        return inv_p.code if inv_p and inv_p.code else None

    @property
    def invoice_product_name(self) -> str | None:
        override = getattr(self, "_resolved_invoice_product_name", None)
        if override:
            return override
        inv_p = getattr(self.product, "invoice_product", None) if self.product else None
        return inv_p.name if inv_p and inv_p.name else None

    @property
    def unit_name(self) -> str | None:
        override = getattr(self, "_resolved_unit_name", None)
        if override:
            return override
        inv_p = getattr(self.product, "invoice_product", None) if self.product else None
        if inv_p and getattr(inv_p, "unit", None):
            return inv_p.unit
        u = getattr(self.product, "unit", None) if self.product else None
        if isinstance(u, str):
            return u.strip() or None
        return u.name if u and getattr(u, "name", None) else None

    @property
    def effective_boxes_per_carton(self) -> int:
        override = getattr(self, "_resolved_boxes_per_carton", None)
        if override and int(override) > 1:
            return int(override)
        inv_p = getattr(self.product, "invoice_product", None) if self.product else None
        inv_bpc = int(getattr(inv_p, "boxes_per_carton", 0) or 0) if inv_p else 0
        if inv_bpc > 1:
            return inv_bpc
        prod_bpc = int(getattr(self.product, "boxes_per_carton", 0) or 0) if self.product else 0
        if prod_bpc > 1:
            return prod_bpc
        return max(1, int(self.boxes_per_carton or 1))