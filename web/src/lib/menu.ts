// src/lib/menu.ts
export interface MenuItem {
  key: string;
  label: string;
  icon: string;
  href: string;
  screenKey?: string;
  children?: Omit<MenuItem, "children">[];
}

export const menuItems: MenuItem[] = [
  { key: "dashboard", label: "Dashboard", icon: "LayoutDashboard", href: "/", screenKey: "dashboard" },
  {
    key: "tax-einvoice",
    label: "Hóa đơn & Thuế",
    icon: "ShieldCheck",
    href: "/sales/daily-cockpit",
    children: [
      { key: "daily-cockpit", label: "Trạm Xuất HĐ Hàng Ngày", icon: "ClipboardCheck", href: "/sales/daily-cockpit", screenKey: "einvoice.cockpit" },
      { key: "sales-invoices", label: "Xuất Hóa Đơn ĐT", icon: "Receipt", href: "/sales/invoices", screenKey: "einvoice.issue" },
      { key: "sales-purchase-invoices", label: "Hóa Đơn Mua Vào (CQT)", icon: "PackagePlus", href: "/sales/purchase-invoices", screenKey: "einvoice.purchase" },
      { key: "accounting-periods", label: "Khóa kỳ kế toán", icon: "ShieldCheck", href: "/sales/accounting-periods", screenKey: "einvoice.periods" },
    ],
  },
  {
    key: "sales",
    label: "Đơn Hàng DMS",
    icon: "ShoppingCart",
    href: "/sales/orders",
    children: [
      { key: "sales-orders", label: "Đơn hàng DMS", icon: "FileText", href: "/sales/orders", screenKey: "sales.orders" },
      { key: "sales-promotions", label: "Chương trình khuyến mãi", icon: "Gift", href: "/sales/promotions", screenKey: "sales.promotions" },
      { key: "sales-stock-variance", label: "Hàng Âm_Dương NVBH", icon: "ArrowRightLeft", href: "/sales/stock-variance", screenKey: "sales.stock_variance" },
      { key: "sales-summary", label: "Tổng hợp đơn hàng", icon: "BarChart2", href: "/sales/summary", screenKey: "sales.summary" },
      { key: "sales-returns", label: "Trả hàng", icon: "RotateCcw", href: "/sales/returns", screenKey: "sales.returns" },
    ],
  },
  {
    key: "warehouse-dispatch",
    label: "Kho & Điều phối",
    icon: "Warehouse",
    href: "/warehouse/delivery-orders",
    children: [
      { key: "warehouse-delivery-orders", label: "Lệnh Giao Hàng (DO)", icon: "ClipboardCheck", href: "/warehouse/delivery-orders", screenKey: "warehouse.delivery_orders" },
      { key: "warehouse-delivery-queue", label: "Hàng chờ xuất kho", icon: "PackageMinus", href: "/warehouse/delivery-queue", screenKey: "warehouse.delivery_queue" },
      { key: "warehouse-inventory", label: "Tồn kho & FEFO / Vị trí", icon: "BoxesIcon", href: "/warehouse/inventory", screenKey: "warehouse.inventory" },
      { key: "warehouse-import", label: "Nhập kho (Lô & HSD)", icon: "PackagePlus", href: "/warehouse/import", screenKey: "warehouse.import" },
    ],
  },
  {
    key: "finance-debts",
    label: "Công nợ & Tài chính",
    icon: "CreditCard",
    href: "/finance/debts",
    children: [
      { key: "finance-debts-overview", label: "Công nợ NV & Khách hàng", icon: "CreditCard", href: "/finance/debts", screenKey: "finance.debts" },
      { key: "admin-debt-transfers", label: "Chuyển & Duyệt công nợ", icon: "ArrowRightLeft", href: "/admin/debt-transfers", screenKey: "finance.debt_transfers" },
    ],
  },
  {
    key: "products",
    label: "Sản phẩm",
    icon: "Package",
    href: "/products/invoice-products",
    children: [
      { key: "products-invoice", label: "Sản phẩm XHĐ", icon: "FileCheck2", href: "/products/invoice-products", screenKey: "products.invoice" },
      { key: "products-list", label: "Sản phẩm CQT", icon: "List", href: "/products", screenKey: "products.cqt" },
      { key: "products-company-management", label: "Sản phẩm DMS", icon: "Building2", href: "/products/company-management", screenKey: "products.dms" },
      { key: "products-dms-non-invoice", label: "Sản phẩm DMS không XHĐ", icon: "Ban", href: "/products/dms-non-invoice", screenKey: "products.dms_non_invoice" },
      { key: "products-suppliers", label: "Từ điển Nhà cung cấp", icon: "Boxes", href: "/products/suppliers", screenKey: "products.suppliers" },
    ],
  },
  {
    key: "customers",
    label: "Khách hàng",
    icon: "Users",
    href: "/customers",
    children: [
      { key: "customers-list", label: "Khách hàng", icon: "List", href: "/customers", screenKey: "customers.list" },
      { key: "customers-stores", label: "Cửa hàng", icon: "Store", href: "/customers/stores", screenKey: "customers.stores" },
      { key: "customers-companies", label: "Công ty quản lý", icon: "Building2", href: "/customers/companies", screenKey: "customers.companies" },
    ],
  },
  {
    key: "employees",
    label: "Nhân viên",
    icon: "Users",
    href: "/employees",
    screenKey: "employees.list",
  },
  {
    key: "system-config",
    label: "Cấu hình Hệ thống",
    icon: "Settings",
    href: "/sales/supplier-configs",
    children: [
      { key: "supplier-configs", label: "Cấu hình NCC & NPP", icon: "Settings", href: "/sales/supplier-configs", screenKey: "admin.system_config" },
      { key: "admin-roles", label: "Phân quyền Nhóm NV", icon: "ShieldCheck", href: "/admin/roles", screenKey: "admin.roles" },
    ],
  },
];
