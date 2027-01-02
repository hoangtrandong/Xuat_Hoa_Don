"use client";
/* eslint-disable react-hooks/set-state-in-effect */
// src/app/sales/create/page.tsx - Tao don hang tu tao (ma don bat dau bang TC-), hien thi chung voi don dong bo tu DMS
import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { CheckCircle2, AlertTriangle, Loader2, RefreshCw, Search, ShoppingCart, Trash2, X } from "lucide-react";
import Badge from "@/components/ui/Badge";
import { API_URL, apiFetch } from "@/lib/api";
import { formatCustomerCode, formatVNDFull, formatNumber, formatUnitPrice, splitCartons } from "@/lib/format";
import { cn } from "@/lib/utils";

interface SystemCustomer {
  id: number;
  code: string;
  name: string;
  type: string;
  tier: string;
  status: string;
  staffCode: string;
  staffName: string;
  storeName: string;
  salesRoute: string;
}

interface SystemProduct {
  id: number;
  sku: string;
  nppCode: string;
  name: string;
  unit: string;
  supplier: string;
  basePrice: number;
  boxesPerCarton: number;
}

interface PromotionRule {
  id: number;
  trigger_type: "QUANTITY" | "AMOUNT" | "CARTON";
  min_quantity: number | null;
  max_quantity: number | null;
  quantity_unit: "CARTON" | "BOX";
  min_amount: number | null;
  max_amount: number | null;
  reward_type: "FREE_QUANTITY" | "DISCOUNT_AMOUNT" | "DISCOUNT_PERCENT";
  reward_value: number;
  reward_unit: "CARTON" | "BOX";
  reward_product_operator?: "AND" | "OR";
  reward_product_ids?: number[];
  reward_product_groups?: number[][];
  reward_product_details?: PromotionRewardProduct[][];
}

interface PromotionRewardProduct {
  product_id: number;
  quantity: number;
  unit: "CARTON" | "BOX";
}

interface PromotionRewardLine {
  productId: number;
  productName: string;
  sku: string;
  quantity: number;
  unit: "CARTON" | "BOX";
  groupIndex: number;
  optionIndex: number;
}

interface PromotionOption {
  id: number;
  code: string;
  name: string;
  product_scope: "SELECTED" | "SUPPLIER";
  supplier: string | null;
  promotion_type: "ORDER" | "AFTER_SALES";
  applied_quantity_unit: "STANDARD" | "SECONDARY";
  minimum_product_quantity: number;
  product_ids: number[];
  product_min_quantities: Record<number, number>;
  rules: PromotionRule[];
}

interface WarehouseOption {
  id: number;
  name: string;
}

interface EmployeeOption {
  id?: number;
  code: string;
  name: string;
  nickname?: string | null;
  position?: string;
  vinamilk_code?: string | null;
  status: string;
}

interface RouteOption {
  name: string;
  customerCount: number;
}

interface CurrentUser {
  username: string;
  full_name: string;
  employee_code: string | null;
  employee_name: string | null;
}

interface Line {
  productId: number;
  productCode: string;
  nppCode: string;
  productName: string;
  unit: string;
  supplier: string;
  boxesPerCarton: number;
  cartons: number;
  boxes: number;
  quantity: number;
  promoQuantity: number;
  price: number;
  discountAmount: number;
  promotionId: number | null;
}

interface PromotionRewardCalculation {
  promoQuantity: number;
  discountAmount: number;
  benefit: number;
  products: PromotionRewardLine[];
}

const customerTypeLabel: Record<string, string> = {
  DISTRIBUTOR: "Nhà phân phối",
  WHOLESALE: "Đại lý",
  HORECA: "HORECA",
  RETAIL: "Cửa hàng",
};

const ORDER_TYPES = ["001-Xuất hàng", "002-Dương Số"] as const;

function todayStr() {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function normalizeText(value: string) {
  return value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/g, "d").replace(/Đ/g, "D").toLowerCase();
}

interface ManualOrderDetailResponse {
  order_number: string;
  customer_code: string;
  order_type: string;
  order_date: string;
  entry_date: string;
  delivery_date: string;
  sales_route: string;
  staff_code: string;
  staff_name: string;
  delivery_employee_code: string;
  delivery_employee_name: string;
  note: string;
  can_edit: boolean;
  edit_blocked_reason: string | null;
  lines: Array<{
    product_code: string;
    quantity: number;
    cartons: number | null;
    boxes: number | null;
    promo_quantity: number;
    unit_price: number;
    discount_amount: number;
    promotion_id: number | null;
  }>;
}

function isCartonUnitLabel(unit: string | null | undefined): boolean {
  const norm = (unit || "").trim().toUpperCase();
  return norm === "THUNG" || norm === "THÙNG" || norm === "CARTON" || norm === "CTN";
}

function defaultUnitPricePerBaseUnit(basePrice: number, unit: string, boxesPerCarton: number): number {
  if (boxesPerCarton > 1 && isCartonUnitLabel(unit) && basePrice > 0) {
    return Math.round((basePrice / boxesPerCarton) * 100) / 100;
  }
  return basePrice;
}

interface CreateOrderBootstrapData {
  customers: SystemCustomer[];
  products: SystemProduct[];
  warehouses: WarehouseOption[];
  employees: EmployeeOption[];
  me: CurrentUser | null;
  fetchedAt: number;
  authKey: string;
}

const BOOTSTRAP_CACHE_TTL_MS = 3 * 60 * 1000;
const BOOTSTRAP_STALE_MS = 45 * 1000;
let bootstrapCache: CreateOrderBootstrapData | null = null;
let bootstrapInFlight: Promise<CreateOrderBootstrapData> | null = null;

function currentAuthCacheKey(): string {
  if (typeof window === "undefined") return "";
  const token =
    window.localStorage.getItem("dms_access_token") ||
    window.localStorage.getItem("access_token") ||
    window.localStorage.getItem("token") ||
    "session";
  const activeDist = window.sessionStorage.getItem("dms-active-distributor-filter") || "ALL";
  return `${token}|dist:${activeDist}`;
}

function getValidBootstrapCache(): CreateOrderBootstrapData | null {
  if (!bootstrapCache) return null;
  if (bootstrapCache.authKey !== currentAuthCacheKey()) {
    bootstrapCache = null;
    return null;
  }
  if (Date.now() - bootstrapCache.fetchedAt > BOOTSTRAP_CACHE_TTL_MS) {
    return null;
  }
  return bootstrapCache;
}

async function fetchWithFallback(primaryUrl: string, fallbackUrl: string): Promise<Response> {
  const res = await apiFetch(primaryUrl);
  if (res.ok || (res.status !== 404 && res.status !== 405)) return res;
  return apiFetch(fallbackUrl);
}

async function fetchCreateOrderBootstrap(force = false): Promise<CreateOrderBootstrapData> {
  const cached = !force ? getValidBootstrapCache() : null;
  if (cached && Date.now() - cached.fetchedAt < BOOTSTRAP_STALE_MS) {
    return cached;
  }
  if (bootstrapInFlight) return bootstrapInFlight;
  const authKey = currentAuthCacheKey();
  bootstrapInFlight = (async () => {
    const [custRes, dmsProdRes, whRes, meRes, empRes] = await Promise.all([
      fetchWithFallback(`${API_URL}/customers/options?limit=10000`, `${API_URL}/customers/?limit=10000`),
      fetchWithFallback(`${API_URL}/product-groups/distributor-products/options`, `${API_URL}/product-groups/distributor-products`),
      apiFetch(`${API_URL}/inventory/warehouses/`),
      apiFetch(`${API_URL}/auth/me`),
      apiFetch(`${API_URL}/employees/?limit=1000`),
    ]);
    if (!custRes.ok) throw new Error("Không thể tải danh sách khách hàng.");
    if (!dmsProdRes.ok) throw new Error("Không thể tải danh sách Sản phẩm DMS.");
    if (!whRes.ok) throw new Error("Không thể tải danh sách kho.");

    const [custRows, dmsProdRows, whRows, me, empRows] = await Promise.all([
      custRes.json() as Promise<Array<Record<string, unknown>>>,
      dmsProdRes.json() as Promise<Array<Record<string, unknown>>>,
      whRes.json() as Promise<Array<{ id: number; name: string }>>,
      meRes.ok ? (meRes.json() as Promise<CurrentUser>) : Promise.resolve(null),
      empRes.ok ? (empRes.json() as Promise<EmployeeOption[]>) : Promise.resolve([]),
    ]);

    const loadedCustomers: SystemCustomer[] = custRows
      .filter((row) => row.status !== "inactive")
      .map((row) => ({
        id: Number(row.id),
        code: String(row.code ?? ""),
        name: String(row.name ?? ""),
        type: customerTypeLabel[String(row.type ?? "")] ?? String(row.type ?? ""),
        tier: String(row.tier ?? ""),
        status: String(row.status ?? "active"),
        staffCode: String(row.staff_code ?? ""),
        staffName: String(row.staff_name ?? ""),
        storeName: String(row.store_name ?? ""),
        salesRoute: String(row.store_route ?? ""),
      }));

    const seenSkus = new Set<string>();
    const loadedProducts: SystemProduct[] = [];
    for (const dp of dmsProdRows) {
      if (dp.status === "inactive") continue;
      const sku = String(dp.distributor_sku ?? "").trim();
      const skuKey = sku.toUpperCase();
      if (!skuKey || seenSkus.has(skuKey)) continue;
      seenSkus.add(skuKey);
      const unit = String(dp.unit ?? "").trim() || "HOP";
      const bpc = Math.max(1, Number(dp.boxes_per_carton ?? 1));
      const rawPrice = Number(dp.unit_price ?? 0);
      loadedProducts.push({
        id: Number(dp.id),
        sku,
        nppCode: sku,
        name: String(dp.distributor_product_name ?? sku).trim() || sku,
        unit,
        supplier: String(dp.supplier ?? "").trim(),
        basePrice: defaultUnitPricePerBaseUnit(rawPrice, unit, bpc),
        boxesPerCarton: bpc,
      });
    }

    const loadedEmployees = (Array.isArray(empRows) ? empRows : []).filter(
      (e) => e.status?.trim().toLowerCase() !== "inactive" && Boolean(e.code?.trim())
    );
    const loadedWarehouses = whRows.map((w) => ({ id: w.id, name: w.name }));

    const data: CreateOrderBootstrapData = {
      customers: loadedCustomers,
      products: loadedProducts,
      warehouses: loadedWarehouses,
      employees: loadedEmployees,
      me,
      fetchedAt: Date.now(),
      authKey,
    };
    bootstrapCache = data;
    return data;
  })().finally(() => {
    bootstrapInFlight = null;
  });
  return bootstrapInFlight;
}

export function prefetchCreateOrderData(): void {
  void fetchCreateOrderBootstrap().catch(() => {
    // Non-blocking warm-up
  });
}

export default function CreateOrderForm({
  editOrderNumber,
  onClose,
  onSaved,
}: {
  editOrderNumber?: string | null;
  onClose?: () => void;
  onSaved?: (orderNumber: string) => void;
}) {
  const isEditMode = Boolean(editOrderNumber);
  const router = useRouter();
  const initialCache = getValidBootstrapCache();
  const [customers, setCustomers] = useState<SystemCustomer[]>(() => initialCache?.customers ?? []);
  const [products, setProducts] = useState<SystemProduct[]>(() => initialCache?.products ?? []);
  const [warehouses, setWarehouses] = useState<WarehouseOption[]>(() => initialCache?.warehouses ?? []);
  const [warehouseId, setWarehouseId] = useState<number | null>(() => initialCache?.warehouses[0]?.id ?? null);
  const [stockMap, setStockMap] = useState<Map<string, number>>(new Map());
  const [stockError, setStockError] = useState("");
  const [stockLoading, setStockLoading] = useState(false);
  const [loading, setLoading] = useState(() => !initialCache || Boolean(editOrderNumber));
  const [loadError, setLoadError] = useState("");
  const [editBlockedReason, setEditBlockedReason] = useState("");

  const [customerQuery, setCustomerQuery] = useState("");
  const [customerOpen, setCustomerOpen] = useState(false);
  const [customerVisibleCount, setCustomerVisibleCount] = useState(100);
  const [selectedCustomer, setSelectedCustomer] = useState<SystemCustomer | null>(null);
  const [orderType, setOrderType] = useState<string>("001-Xuất hàng");
  const [createdBy, setCreatedBy] = useState(() => initialCache?.me?.full_name || initialCache?.me?.username || "");
  const [staffCode, setStaffCode] = useState(() => (!editOrderNumber && initialCache?.me?.employee_code) ? initialCache.me.employee_code : "");
  const [staffName, setStaffName] = useState(() => (!editOrderNumber && initialCache?.me?.employee_code) ? (initialCache.me.employee_name ?? "") : "");
  const [staffCodeOpen, setStaffCodeOpen] = useState(false);
  const [staffNameOpen, setStaffNameOpen] = useState(false);
  const [staffCodeSearching, setStaffCodeSearching] = useState(false);
  const [staffNameSearching, setStaffNameSearching] = useState(false);
  const hasOwnStaffRef = useRef(Boolean(initialCache?.me?.employee_code));
  const [allEmployees, setAllEmployees] = useState<EmployeeOption[]>(() => initialCache?.employees ?? []);
  const [deliveryEmployeeCode, setDeliveryEmployeeCode] = useState("");
  const [deliveryEmployeeName, setDeliveryEmployeeName] = useState("");
  const [deliveryQuery, setDeliveryQuery] = useState("");
  const [deliveryOpen, setDeliveryOpen] = useState(false);
  const [orderDate, setOrderDate] = useState(todayStr());
  const [entryDate, setEntryDate] = useState(todayStr());
  const [deliveryDate, setDeliveryDate] = useState(todayStr());
  const [salesRoute, setSalesRoute] = useState("");
  const [routeOpen, setRouteOpen] = useState(false);
  const [routeSearching, setRouteSearching] = useState(false);
  const [orderNumber, setOrderNumber] = useState(editOrderNumber ?? "");
  const [orderNumberError, setOrderNumberError] = useState("");
  const [promotions, setPromotions] = useState<PromotionOption[]>([]);
  const [promotionError, setPromotionError] = useState("");
  const [loadingPromotions, setLoadingPromotions] = useState(false);
  const [promotionsLoaded, setPromotionsLoaded] = useState(false);

  const [productQuery, setProductQuery] = useState("");
  const [productOpen, setProductOpen] = useState(false);
  const [productVisibleCount, setProductVisibleCount] = useState(100);
  const [lines, setLines] = useState<Line[]>([]);
  const [pickError, setPickError] = useState("");
  const [note, setNote] = useState("");
  const [submitError, setSubmitError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Tai du lieu that tu he thong: khach hang, Danh sach SKU, kho (su dung endpoint nhe + SWR cache)
  useEffect(() => {
    let cancelled = false;
    function applyBootstrap(data: CreateOrderBootstrapData, isEdit: boolean) {
      if (data.me?.employee_code) {
        hasOwnStaffRef.current = true;
        if (!isEdit) {
          setStaffCode((prev) => prev || data.me?.employee_code || "");
          setStaffName((prev) => prev || data.me?.employee_name || "");
        }
      }
      setCreatedBy(data.me?.full_name || data.me?.username || "");
      setAllEmployees(data.employees);
      setCustomers(data.customers);
      setProducts(data.products);
      setWarehouses(data.warehouses);
      if (data.warehouses.length > 0) {
        setWarehouseId((prev) => prev ?? data.warehouses[0].id);
      }
    }

    async function load() {
      try {
        const cached = getValidBootstrapCache();
        if (cached && !editOrderNumber) {
          applyBootstrap(cached, false);
          setLoading(false);
          const key = new URLSearchParams(window.location.search).get("customer");
          if (key) {
            const c = cached.customers.find((x) => x.code === key);
            if (c) selectCustomer(c);
          }
          // Neu cache cu hon 45s thi am tham lam moi o nen (stale-while-revalidate)
          if (Date.now() - cached.fetchedAt >= BOOTSTRAP_STALE_MS) {
            void fetchCreateOrderBootstrap(true)
              .then((fresh) => {
                if (!cancelled) applyBootstrap(fresh, false);
              })
              .catch(() => { /* giu du lieu cache */ });
          }
          return;
        }

        const editReq = editOrderNumber
          ? apiFetch(`${API_URL}/sync/vinamilk-orders/manual/${encodeURIComponent(editOrderNumber)}`)
          : Promise.resolve(null);
        const [data, editRes] = await Promise.all([fetchCreateOrderBootstrap(), editReq]);
        if (editOrderNumber && editRes && !editRes.ok) {
          const errPayload = (await editRes.json().catch(() => ({}))) as { detail?: string };
          throw new Error(errPayload.detail || `Không thể tải thông tin đơn ${editOrderNumber}.`);
        }
        const editDetail = editOrderNumber && editRes
          ? ((await editRes.json()) as ManualOrderDetailResponse)
          : null;
        if (cancelled) return;

        applyBootstrap(data, Boolean(editDetail));
        const loadedCustomers = data.customers;
        const loadedProducts = data.products;

        if (editDetail) {
          setOrderNumber(editDetail.order_number);
          setOrderType(editDetail.order_type || "001-Xuất hàng");
          setOrderDate(editDetail.order_date || todayStr());
          setEntryDate(editDetail.entry_date || todayStr());
          setDeliveryDate(editDetail.delivery_date || todayStr());
          setSalesRoute(editDetail.sales_route || "");
          setStaffCode(editDetail.staff_code || "");
          setStaffName(editDetail.staff_name || "");
          setDeliveryEmployeeCode(editDetail.delivery_employee_code || "");
          setDeliveryEmployeeName(editDetail.delivery_employee_name || "");
          setNote(editDetail.note || "");
          setEditBlockedReason(editDetail.can_edit ? "" : (editDetail.edit_blocked_reason || "Đơn hàng này hiện không thể chỉnh sửa."));
          const matchedCustomer = loadedCustomers.find(
            (c) => c.code.trim().toUpperCase() === editDetail.customer_code.trim().toUpperCase()
          );
          if (matchedCustomer) setSelectedCustomer(matchedCustomer);
          const productBySku = new Map(loadedProducts.map((p) => [p.sku.trim().toUpperCase(), p]));
          const restoredLines: Line[] = [];
          for (const rawLine of editDetail.lines) {
            const matchedProduct = productBySku.get(rawLine.product_code.trim().toUpperCase());
            if (!matchedProduct) continue;
            const qty = Math.max(0, Number(rawLine.quantity ?? 0));
            const bpc = matchedProduct.boxesPerCarton;
            const cartons = rawLine.cartons != null ? Math.max(0, Number(rawLine.cartons)) : (bpc > 1 ? Math.floor(qty / bpc) : 0);
            const boxes = rawLine.boxes != null ? Math.max(0, Number(rawLine.boxes)) : (bpc > 1 ? qty % bpc : qty);
            restoredLines.push({
              productId: matchedProduct.id,
              productCode: matchedProduct.sku,
              nppCode: matchedProduct.nppCode,
              productName: matchedProduct.name,
              unit: matchedProduct.unit,
              supplier: matchedProduct.supplier,
              boxesPerCarton: bpc,
              cartons,
              boxes,
              quantity: qty,
              promoQuantity: Number(rawLine.promo_quantity ?? 0),
              price: Number(rawLine.unit_price ?? matchedProduct.basePrice),
              discountAmount: Number(rawLine.discount_amount ?? 0),
              promotionId: rawLine.promotion_id ?? null,
            });
          }
          setLines(restoredLines);
        } else {
          const key = new URLSearchParams(window.location.search).get("customer");
          if (key) {
            const c = loadedCustomers.find((x) => x.code === key);
            if (c) selectCustomer(c);
          }
        }
      } catch (error) {
        if (!cancelled) setLoadError(error instanceof Error ? error.message : "Không thể tải dữ liệu.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [editOrderNumber]);

  // Ton kha dung theo kho (chi de canh bao)
  useEffect(() => {
    if (warehouseId == null) return;
    let cancelled = false;
    setStockLoading(true);
    setStockError("");
    setStockMap(new Map());
    apiFetch(`${API_URL}/inventory/stock-levels/?warehouse_id=${warehouseId}`)
      .then(async (res) => {
        if (!res.ok) throw new Error("Không thể tải tồn kho của kho đã chọn.");
        return (await res.json()) as Array<{ product_code: string; available: number }>;
      })
      .then((rows) => {
        if (!cancelled) setStockMap(new Map(rows.map((r) => [r.product_code.toUpperCase(), Number(r.available ?? 0)])));
      })
      .catch((error: unknown) => {
        if (!cancelled) setStockError(error instanceof Error ? error.message : "Không thể tải tồn kho.");
      })
      .finally(() => {
        if (!cancelled) setStockLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [warehouseId]);

  useEffect(() => {
    if (isEditMode) return;
    let cancelled = false;
    setOrderNumberError("");
    apiFetch(`${API_URL}/sync/vinamilk-orders/manual/next-number?order_date=${orderDate}`)
      .then(async (res) => {
        if (!res.ok) throw new Error("Không thể lấy mã đơn dự kiến.");
        return (await res.json()) as { order_number: string };
      })
      .then((result) => {
        if (!cancelled) setOrderNumber(result.order_number);
      })
      .catch(() => {
        if (!cancelled) {
          setOrderNumber("");
          setOrderNumberError("Không thể tải mã dự kiến; mã sẽ được cấp khi lưu.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [orderDate, isEditMode]);

  function selectCustomer(c: SystemCustomer) {
    setSelectedCustomer(c);
    setPromotions([]);
    setPromotionsLoaded(false);
    setPromotionError("");
    setLines((previous) => previous.map((line) => ({
      ...line,
      promotionId: null,
      promoQuantity: 0,
      discountAmount: 0,
    })));
    // Tai khoan gan nhan vien: giu NVBH la nguoi dang nhap. Tai khoan quan tri: dung NVBH cua khach hang.
    if (!hasOwnStaffRef.current) {
      setStaffCode(c.staffCode);
      setStaffName(c.staffName);
    }
    setSalesRoute(c.salesRoute);
    setCustomerOpen(false);
    setCustomerQuery("");
  }

  function clearCustomer() {
    setSelectedCustomer(null);
    setPromotions([]);
    setPromotionsLoaded(false);
    setPromotionError("");
    setLines((previous) => previous.map((line) => ({
      ...line,
      promotionId: null,
      promoQuantity: 0,
      discountAmount: 0,
    })));
  }

  function changeStaffCode(nextCode: string) {
    setStaffCode(nextCode);
    setPromotions([]);
    setPromotionsLoaded(false);
    setPromotionError("");
    setLines((previous) => previous.map((line) => ({
      ...line,
      promotionId: null,
      promoQuantity: 0,
      discountAmount: 0,
    })));
  }

  function selectSalesStaff(emp: EmployeeOption) {
    const codeChanged = emp.code.trim().toUpperCase() !== staffCode.trim().toUpperCase();
    setStaffCode(emp.code);
    setStaffName(emp.name);
    setStaffCodeOpen(false);
    setStaffNameOpen(false);
    setStaffCodeSearching(false);
    setStaffNameSearching(false);
    if (codeChanged) {
      setPromotions([]);
      setPromotionsLoaded(false);
      setPromotionError("");
      setLines((previous) => previous.map((line) => ({
        ...line,
        promotionId: null,
        promoQuantity: 0,
        discountAmount: 0,
      })));
    }
  }

  function clearSalesStaff() {
    changeStaffCode("");
    setStaffName("");
  }

  function selectDeliveryEmployee(emp: EmployeeOption) {
    setDeliveryEmployeeCode(emp.code);
    setDeliveryEmployeeName(emp.name);
    setDeliveryQuery("");
    setDeliveryOpen(false);
  }

  function clearDeliveryEmployee() {
    setDeliveryEmployeeCode("");
    setDeliveryEmployeeName("");
    setDeliveryQuery("");
  }

  // Danh sach NV ban hang: uu tien NVKD/kinh doanh, bo sung NVBH tu khach hang DMS neu chua co trong bang employees
  const salesStaffOptions = useMemo<EmployeeOption[]>(() => {
    const seen = new Set<string>();
    const list: EmployeeOption[] = [];
    const isSalesPosition = (pos?: string) => {
      const p = normalizeText(pos || "");
      return p.includes("nvkd") || p.includes("kinh doanh") || p.includes("sales") || p.includes("ban hang");
    };
    const sortedEmployees = [...allEmployees].sort((a, b) => {
      const aSales = isSalesPosition(a.position) ? 0 : 1;
      const bSales = isSalesPosition(b.position) ? 0 : 1;
      if (aSales !== bSales) return aSales - bSales;
      return a.code.localeCompare(b.code, "vi");
    });
    for (const emp of sortedEmployees) {
      const key = emp.code.trim().toUpperCase();
      if (!key || seen.has(key)) continue;
      seen.add(key);
      if (emp.vinamilk_code?.trim()) seen.add(emp.vinamilk_code.trim().toUpperCase());
      list.push(emp);
    }
    for (const c of customers) {
      const code = c.staffCode.trim();
      const key = code.toUpperCase();
      if (!key || seen.has(key)) continue;
      seen.add(key);
      list.push({
        code,
        name: c.staffName.trim() || code,
        position: "NVBH (DMS)",
        status: "active",
      });
    }
    return list;
  }, [allEmployees, customers]);

  // Danh sach NV giao nhan: uu tien Doi xe / Giao nhan / Giao hang, tiep theo la ma NV*
  const deliveryEmployees = useMemo<EmployeeOption[]>(() => {
    const isDeliveryPosition = (pos?: string) => {
      const p = normalizeText(pos || "");
      return p.includes("doi xe") || p.includes("giao") || p.includes("tai xe") || p.includes("driver");
    };
    return [...allEmployees].sort((a, b) => {
      const aDeliv = isDeliveryPosition(a.position) ? 0 : a.code.trim().toUpperCase().startsWith("NV") ? 1 : 2;
      const bDeliv = isDeliveryPosition(b.position) ? 0 : b.code.trim().toUpperCase().startsWith("NV") ? 1 : 2;
      if (aDeliv !== bDeliv) return aDeliv - bDeliv;
      return a.code.localeCompare(b.code, "vi");
    });
  }, [allEmployees]);

  const selectedDeliveryEmployee = useMemo(() => {
    if (!deliveryEmployeeCode) return null;
    const found = deliveryEmployees.find(
      (e) => e.code.trim().toUpperCase() === deliveryEmployeeCode.trim().toUpperCase()
    );
    if (found) return found;
    return {
      code: deliveryEmployeeCode,
      name: deliveryEmployeeName || deliveryEmployeeCode,
      status: "active",
    } as EmployeeOption;
  }, [deliveryEmployeeCode, deliveryEmployeeName, deliveryEmployees]);

  const filteredStaffByCode = useMemo(() => {
    const q = staffCodeSearching ? normalizeText(staffCode.trim()) : "";
    if (!q) return salesStaffOptions;
    return salesStaffOptions.filter((emp) =>
      [emp.code, emp.vinamilk_code || "", emp.name, emp.nickname || "", emp.position || ""].some((v) =>
        normalizeText(v).includes(q)
      )
    );
  }, [staffCode, staffCodeSearching, salesStaffOptions]);

  const filteredStaffByName = useMemo(() => {
    const q = staffNameSearching ? normalizeText(staffName.trim()) : "";
    if (!q) return salesStaffOptions;
    return salesStaffOptions.filter((emp) =>
      [emp.name, emp.nickname || "", emp.code, emp.vinamilk_code || "", emp.position || ""].some((v) =>
        normalizeText(v).includes(q)
      )
    );
  }, [staffName, staffNameSearching, salesStaffOptions]);

  const filteredDeliveryEmployees = useMemo(() => {
    const q = normalizeText(deliveryQuery.trim());
    if (!q) return deliveryEmployees;
    return deliveryEmployees.filter((emp) =>
      [emp.code, emp.name, emp.nickname || "", emp.position || ""].some((v) =>
        normalizeText(v).includes(q)
      )
    );
  }, [deliveryQuery, deliveryEmployees]);

  // Danh sach Tuyen ban hang tong hop tu danh muc khach hang
  const routeOptions = useMemo<RouteOption[]>(() => {
    const counts = new Map<string, number>();
    for (const c of customers) {
      const route = c.salesRoute.trim();
      if (!route) continue;
      counts.set(route, (counts.get(route) ?? 0) + 1);
    }
    return Array.from(counts.entries())
      .map(([name, customerCount]) => ({ name, customerCount }))
      .sort((a, b) => a.name.localeCompare(b.name, "vi"));
  }, [customers]);

  const filteredRoutes = useMemo(() => {
    const q = routeSearching ? normalizeText(salesRoute.trim()) : "";
    if (!q) return routeOptions;
    return routeOptions.filter((r) => normalizeText(r.name).includes(q));
  }, [salesRoute, routeSearching, routeOptions]);

  const matchedCustomers = useMemo(() => {
    const q = normalizeText(customerQuery.trim());
    const selectedRouteNorm = normalizeText(salesRoute.trim());
    const list = q
      ? customers.filter((c) =>
          [c.code, c.name, c.staffCode, c.staffName, c.storeName, c.salesRoute].some((v) => normalizeText(v).includes(q))
        )
      : customers;
    if (selectedRouteNorm) {
      return [...list].sort((a, b) => {
        const aMatch = normalizeText(a.salesRoute.trim()) === selectedRouteNorm ? 0 : 1;
        const bMatch = normalizeText(b.salesRoute.trim()) === selectedRouteNorm ? 0 : 1;
        return aMatch - bMatch;
      });
    }
    return list;
  }, [customerQuery, customers, salesRoute]);

  const filteredCustomers = useMemo(
    () => matchedCustomers.slice(0, customerVisibleCount),
    [matchedCustomers, customerVisibleCount]
  );

  const matchedProducts = useMemo(() => {
    const q = normalizeText(productQuery.trim());
    return q
      ? products.filter((p) => [p.sku, p.name, p.supplier].some((v) => normalizeText(v).includes(q)))
      : products;
  }, [productQuery, products]);

  const filteredProducts = useMemo(
    () => matchedProducts.slice(0, productVisibleCount),
    [matchedProducts, productVisibleCount]
  );

  const lineValue = (l: Line) => Math.round(l.price * l.quantity);
  const subtotal = lines.reduce((s, l) => s + lineValue(l), 0);
  const totalDiscount = lines.reduce((s, l) => s + Math.min(l.discountAmount, lineValue(l)), 0);
  const total = subtotal - totalDiscount;
  const stockOf = (code: string) => stockMap.get(code.toUpperCase());

  const [creditStatus, setCreditStatus] = useState<{
    exceeded: boolean;
    credit_limit: number | null;
    current_debt: number;
    remaining_credit: number | null;
    excess_amount: number;
  } | null>(null);

  useEffect(() => {
    if (!selectedCustomer?.code) {
      setCreditStatus(null);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const res = await apiFetch(
          `${API_URL}/sync/vinamilk-orders/customer-credit-status?customer_code=${encodeURIComponent(selectedCustomer.code)}&order_amount=${Math.max(0, Math.round(total))}`
        );
        if (res.ok && !cancelled) {
          setCreditStatus(await res.json());
        }
      } catch {
        // Non-blocking UI hint
      }
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [selectedCustomer?.code, total]);

  function promotionMatchesProduct(promotion: PromotionOption, line: Line) {
    return promotion.product_scope === "SUPPLIER"
      ? (promotion.supplier ?? "").trim().toLocaleLowerCase() === line.supplier.trim().toLocaleLowerCase()
      : promotion.product_ids.includes(line.productId);
  }

  function getPromotionReward(promotion: PromotionOption, line: Line) {
    if (!promotionMatchesProduct(promotion, line)) return null;
    const minimumQuantity = promotion.product_scope === "SELECTED"
      ? Math.max(1, Number(promotion.product_min_quantities[line.productId] ?? 1))
      : 1;
    if (line.quantity < minimumQuantity) return null;
    const value = line.quantity * line.price;
    const cartons = splitCartons(line.quantity, line.boxesPerCarton).cartons;
    let best: PromotionRewardCalculation | null = null;
    for (const rule of promotion.rules) {
      const quantityRule = rule.trigger_type === "QUANTITY" || rule.trigger_type === "CARTON";
      const threshold = quantityRule ? (rule.min_quantity ?? 1) : (rule.min_amount ?? 0);
      const basis = quantityRule
        ? (rule.quantity_unit === "CARTON" ? cartons : line.quantity)
        : value;
      const maximum = quantityRule ? rule.max_quantity : rule.max_amount;
      if (maximum != null && basis > maximum) continue;
      const repeats = threshold > 0 ? Math.floor(basis / threshold) : 0;
      if (repeats < 1) continue;
      let candidate: { promoQuantity: number; discountAmount: number };
      let rewardProducts: PromotionRewardLine[] = [];
      if (rule.reward_type === "FREE_QUANTITY") {
        const configuredGroups = rule.reward_product_details?.length
          ? rule.reward_product_details
          : rule.reward_product_groups?.length
            ? rule.reward_product_groups.map((group) => group.map((product_id) => ({
                product_id,
                quantity: rule.reward_value,
                unit: rule.reward_unit,
              })))
            : rule.reward_product_ids?.length
              ? [rule.reward_product_ids.map((product_id) => ({
                  product_id,
                  quantity: rule.reward_value,
                  unit: rule.reward_unit,
                }))]
              : [];
        rewardProducts = configuredGroups.flatMap((group, groupIndex) => group.flatMap((configured, optionIndex) => {
          const product = products.find((item) => item.id === configured.product_id);
          if (!product) return [];
          return [{
            productId: product.id,
            productName: product.name,
            sku: product.sku,
            quantity: configured.quantity * repeats,
            unit: configured.unit,
            groupIndex,
            optionIndex,
          }];
        }));
        const selectedRewardProducts = rewardProducts.filter((item) => item.optionIndex === 0);
        const rewardedUnits = selectedRewardProducts.length
          ? selectedRewardProducts.reduce((sum, item) => {
              const product = products.find((entry) => entry.id === item.productId);
              return sum + item.quantity * (item.unit === "CARTON" ? product?.boxesPerCarton ?? 1 : 1);
            }, 0)
          : rule.reward_value * repeats;
        candidate = { promoQuantity: rewardedUnits, discountAmount: 0 };
      } else if (rule.reward_type === "DISCOUNT_PERCENT") {
        const pct = Math.min(Math.max(Number(rule.reward_value || 0), 0), 100);
        candidate = { promoQuantity: 0, discountAmount: Math.min(value, Math.round(value * pct / 100)) };
      } else {
        candidate = { promoQuantity: 0, discountAmount: Math.min(value, rule.reward_value * repeats) };
      }
      const selectedGiftValue = rewardProducts
        .filter((item) => item.optionIndex === 0)
        .reduce((sum, item) => {
          const product = products.find((entry) => entry.id === item.productId);
          const quantity = item.quantity * (item.unit === "CARTON" ? product?.boxesPerCarton ?? 1 : 1);
          return sum + quantity * (product?.basePrice ?? 0);
        }, 0);
      const benefit = (rewardProducts.length ? selectedGiftValue : candidate.promoQuantity * line.price)
        + candidate.discountAmount;
      if (!best || benefit > best.benefit) {
        best = { ...candidate, benefit, products: rewardProducts };
      }
    }
    return best;
  }

  function getQualifyingPromotions(line: Line, currentLines: Line[], candidates: PromotionOption[] = promotions) {
    return candidates.filter((promotion) => {
      if (promotion.promotion_type !== "ORDER" || !promotionMatchesProduct(promotion, line)) return false;
      const minimumProductQuantity = Math.max(1, Number(promotion.minimum_product_quantity ?? 1));
      const matchingProductCount = currentLines.filter((candidate) => {
        if (!promotionMatchesProduct(promotion, candidate)) return false;
        const minimumQuantity = promotion.product_scope === "SELECTED"
          ? Math.max(1, Number(promotion.product_min_quantities[candidate.productId] ?? 1))
          : 1;
        return candidate.quantity >= minimumQuantity;
      }).length;
      return matchingProductCount >= minimumProductQuantity && getPromotionReward(promotion, line) != null;
    });
  }

  function addProduct(product: SystemProduct) {
    setPickError("");
    if (lines.some((l) => l.productCode === product.sku)) {
      setPickError("Sản phẩm đã có trong đơn hàng.");
      return;
    }
    setLines((prev) => [
      ...prev,
      {
        productId: product.id,
        productCode: product.sku,
        nppCode: product.nppCode,
        productName: product.name,
        unit: product.unit,
        supplier: product.supplier,
        boxesPerCarton: product.boxesPerCarton,
        cartons: 0,
        boxes: product.boxesPerCarton > 1 ? 0 : 1,
        quantity: product.boxesPerCarton > 1 ? 0 : 1,
        promoQuantity: 0,
        price: product.basePrice,
        discountAmount: 0,
        promotionId: null,
      },
    ]);
    setProductQuery("");
    setProductOpen(false);
  }

  function updateLine(idx: number, patch: Partial<Line>) {
    setLines((prev) => prev.map((line, i) => {
      if (i !== idx) return line;
      const next = { ...line, ...patch };
      if ("cartons" in patch || "boxes" in patch) {
        next.cartons = Math.max(0, next.cartons);
        next.boxes = next.boxesPerCarton > 1
          ? Math.min(next.boxesPerCarton - 1, Math.max(0, next.boxes))
          : Math.max(0, next.boxes);
        next.quantity = next.boxesPerCarton > 1
          ? next.cartons * next.boxesPerCarton + next.boxes
          : next.boxes;
      }
      if (orderType === "001-Xuất hàng" && next.promotionId != null) {
        const promotion = promotions.find((item) => item.id === next.promotionId);
        const reward = promotion ? getPromotionReward(promotion, next) : null;
        if (reward) {
          next.promoQuantity = reward.promoQuantity;
          next.discountAmount = reward.discountAmount;
        } else {
          next.promotionId = null;
          next.promoQuantity = 0;
          next.discountAmount = 0;
        }
      }
      return next;
    }));
  }

  function updateLineQuantity(idx: number, quantity: number) {
    const line = lines[idx];
    if (!line) return;
    const safeQuantity = Math.max(0, Math.floor(quantity));
    const { cartons, looseBoxes: boxes } = splitCartons(safeQuantity, line.boxesPerCarton);
    updateLine(idx, { cartons, boxes });
  }

  function applyPromotion(idx: number, promotionId: number | null) {
    setLines((prev) => prev.map((line, i) => {
      if (i !== idx) return line;
      const promotion = promotions.find((item) => item.id === promotionId);
      const reward = promotionId == null || !promotion
        ? null
        : getPromotionReward(promotion, line);
      return {
        ...line,
        promotionId: reward ? promotionId : null,
        promoQuantity: reward?.promoQuantity ?? 0,
        discountAmount: reward?.discountAmount ?? 0,
      };
    }));
  }

  function changeOrderType(nextType: string) {
    setOrderType(nextType);
    setLines((previous) => previous.map((line) => ({
      ...line,
      promotionId: null,
      promoQuantity: 0,
      discountAmount: 0,
    })));
  }

  function changeOrderDate(nextDate: string) {
    setOrderDate(nextDate);
    setPromotions([]);
    setPromotionsLoaded(false);
    setPromotionError("");
    setLines((previous) => previous.map((line) => line.promotionId == null
      ? line
      : { ...line, promotionId: null, promoQuantity: 0, discountAmount: 0 }));
  }

  async function loadPromotions() {
    if (!selectedCustomer) {
      setPromotionError("Vui lòng chọn khách hàng trước khi tải chương trình khuyến mãi.");
      return;
    }
    setLoadingPromotions(true);
    setPromotionError("");
    try {
      const params = new URLSearchParams({
        on_date: orderDate,
        customer_code: selectedCustomer.code,
      });
      if (staffCode.trim()) params.set("employee_code", staffCode.trim());
      const response = await apiFetch(`${API_URL}/promotions/available?${params.toString()}`);
      if (!response.ok) throw new Error("Không thể tải chương trình khuyến mãi khả dụng.");
      const result = (await response.json()) as PromotionOption[];
      setPromotions(result);
      setPromotionsLoaded(true);
    } catch (error) {
      setPromotionError(error instanceof Error ? error.message : "Không thể tải chương trình khuyến mãi.");
    } finally {
      setLoadingPromotions(false);
    }
  }

  function removeLine(idx: number) {
    setLines((prev) => prev.filter((_, i) => i !== idx));
  }

  async function handleSubmit() {
    setSubmitError("");
    if (editBlockedReason) {
      setSubmitError(editBlockedReason);
      return;
    }
    if (!selectedCustomer) {
      setSubmitError("Vui lòng chọn khách hàng.");
      return;
    }
    if (lines.length === 0) {
      setSubmitError("Vui lòng thêm ít nhất 1 sản phẩm vào đơn.");
      return;
    }
    if (lines.some((l) => l.quantity <= 0)) {
      setSubmitError("Số lượng sản phẩm phải lớn hơn 0.");
      return;
    }
    setSubmitting(true);
    try {
      const endpoint = isEditMode && editOrderNumber
        ? `${API_URL}/sync/vinamilk-orders/manual/${encodeURIComponent(editOrderNumber)}`
        : `${API_URL}/sync/vinamilk-orders/manual`;
      const response = await apiFetch(endpoint, {
        method: isEditMode ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          customer_code: selectedCustomer.code,
          order_type: orderType,
          order_date: orderDate || null,
          entry_date: entryDate || null,
          delivery_date: deliveryDate || null,
          sales_route: salesRoute.trim() || null,
          staff_code: staffCode.trim() || null,
          staff_name: staffName.trim() || null,
          delivery_employee_code: deliveryEmployeeCode || null,
          delivery_employee_name: selectedDeliveryEmployee?.name ?? (deliveryEmployeeName.trim() || null),
          customer_address: null,
          note: note.trim() || null,
          lines: lines.map((l) => ({
            product_code: l.productCode,
            quantity: l.quantity,
            cartons: l.cartons,
            boxes: l.boxes,
            promo_quantity: l.promoQuantity,
            unit_price: l.price,
            discount_amount: l.discountAmount,
            promotion_id: orderType === "001-Xuất hàng" ? l.promotionId : null,
          })),
        }),
      });
      const payload = (await response.json().catch(() => ({}))) as { order_number?: string; detail?: unknown };
      if (!response.ok) {
        throw new Error(typeof payload.detail === "string" ? payload.detail : "Không thể lưu đơn hàng.");
      }
      const savedOrderNumber = payload.order_number ?? editOrderNumber ?? "";
      window.sessionStorage.setItem("dms-order-created", savedOrderNumber);
      if (onSaved) onSaved(savedOrderNumber);
      else router.push("/sales/orders");
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : "Không thể lưu đơn hàng.");
    } finally {
      setSubmitting(false);
    }
  }

  const submitHandlerRef = useRef(handleSubmit);
  submitHandlerRef.current = handleSubmit;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "F9") return;
      event.preventDefault();
      if (!selectedCustomer || lines.length === 0 || submitting || Boolean(editBlockedReason)) return;
      void submitHandlerRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedCustomer, lines.length, submitting, editBlockedReason]);

  const inputCls =
    "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

  return (
    <div className="overflow-hidden border border-slate-400 bg-white shadow-lg">
      <header className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
        <div className="flex items-center gap-2">
          <ShoppingCart size={17} className="text-red-500" />
          <h1 className="text-xs font-bold uppercase">
            {isEditMode ? `Chỉnh sửa đơn đặt hàng ${orderNumber}` : "Thêm mới đơn đặt hàng"}
          </h1>
        </div>
        <button type="button" onClick={() => onClose ? onClose() : router.push("/sales/orders")} className="rounded p-1 text-white hover:bg-white/10" aria-label="Đóng tạo đơn hàng">
          <X size={16} />
        </button>
      </header>

      <div className="max-h-[calc(100vh-12rem)] overflow-y-auto">
        {(submitError || loadError || editBlockedReason) && (
          <div role="alert" className="mx-3 mt-2 flex items-center gap-2 border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            <AlertTriangle size={14} /> {submitError || loadError || editBlockedReason}
          </div>
        )}

        <section className="border-b border-slate-200 px-3 py-2.5">
          <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
            <label className="min-w-0 text-[10px] font-semibold text-slate-600">Số phiếu
              <input readOnly value={orderNumber || "Mã sẽ được cấp khi lưu"} className={cn(inputCls, "mt-0.5 bg-slate-50")} />
              {orderNumberError && <span className="mt-0.5 block text-[9px] font-normal text-amber-700">{orderNumberError}</span>}
            </label>
            <label className="text-[10px] font-semibold text-slate-600">Ngày đơn
              <input type="date" value={orderDate} onChange={(e) => changeOrderDate(e.target.value)} className={cn(inputCls, "mt-0.5")} />
            </label>
            <label className="text-[10px] font-semibold text-slate-600">Ngày nhập
              <input type="date" value={entryDate} onChange={(e) => setEntryDate(e.target.value)} className={cn(inputCls, "mt-0.5")} />
            </label>
            <label className="text-[10px] font-semibold text-slate-600">Ngày giao
              <input type="date" value={deliveryDate} onChange={(e) => setDeliveryDate(e.target.value)} className={cn(inputCls, "mt-0.5")} />
            </label>

            <div className="relative min-w-0 text-[10px] font-semibold text-slate-600 sm:col-span-2">
              Khách hàng
              {selectedCustomer ? (
                <div className="mt-0.5 flex min-h-7 items-center gap-2 rounded border border-slate-300 bg-white px-2 py-1 text-xs">
                  <span className="shrink-0 font-semibold" title={selectedCustomer.code}>
                    {formatCustomerCode(selectedCustomer.code)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-slate-700">{selectedCustomer.name}</span>
                    {selectedCustomer.storeName && (
                      <span className="block truncate text-[10px] font-normal text-slate-500">
                        Cửa hàng: {selectedCustomer.storeName}
                      </span>
                    )}
                  </span>
                  <button
                    type="button"
                    onClick={() => { clearCustomer(); setCustomerOpen(true); }}
                    className="shrink-0 text-slate-400 hover:text-red-600"
                    aria-label="Đổi khách hàng"
                    title="Đổi khách hàng"
                  >
                    <X size={13} />
                  </button>
                </div>
              ) : (
                <div className="relative mt-0.5">
                  <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                  <input
                    value={customerQuery}
                    onChange={(e) => { setCustomerQuery(e.target.value); setCustomerVisibleCount(100); setCustomerOpen(true); }}
                    onFocus={() => { setCustomerVisibleCount(100); setCustomerOpen(true); }}
                    onBlur={() => setTimeout(() => setCustomerOpen(false), 150)}
                    placeholder={loading ? "Đang tải khách hàng..." : `Nhập mã hoặc tên khách hàng (${formatNumber(customers.length)} KH)`}
                    className={cn(inputCls, "pl-7")}
                  />
                </div>
              )}
              {selectedCustomer && creditStatus && creditStatus.credit_limit != null && creditStatus.credit_limit > 0 && (
                <div
                  className={cn(
                    "mt-1 rounded border px-2 py-1 text-[10px] font-medium",
                    creditStatus.exceeded
                      ? "border-amber-300 bg-amber-50 text-amber-800"
                      : "border-emerald-200 bg-emerald-50 text-emerald-800"
                  )}
                >
                  Hạn mức: <strong>{creditStatus.credit_limit.toLocaleString("vi-VN")}đ</strong> · Đang nợ:{" "}
                  <strong>{creditStatus.current_debt.toLocaleString("vi-VN")}đ</strong> · Còn lại:{" "}
                  <strong>{(creditStatus.remaining_credit ?? 0).toLocaleString("vi-VN")}đ</strong>
                  {creditStatus.exceeded && (
                    <span className="ml-1 font-bold text-rose-700">
                      (Vượt {creditStatus.excess_amount.toLocaleString("vi-VN")}đ — sau khi lưu sẽ chờ Quản lý/Kế toán duyệt trước khi tạo DO)
                    </span>
                  )}
                </div>
              )}
              {customerOpen && !loading && !selectedCustomer && (
                <div
                  className="absolute left-0 right-0 top-full z-30 mt-1 max-h-80 overflow-y-auto border border-slate-200 bg-white shadow-xl"
                  onScroll={(e) => {
                    const el = e.currentTarget;
                    if (
                      filteredCustomers.length < matchedCustomers.length &&
                      el.scrollTop + el.clientHeight >= el.scrollHeight - 80
                    ) {
                      setCustomerVisibleCount((prev) => prev + 100);
                    }
                  }}
                >
                  {matchedCustomers.length > 0 && (
                    <div className="sticky top-0 border-b border-slate-100 bg-slate-50 px-2.5 py-1 text-[10px] font-normal text-slate-500">
                      Hiển thị {formatNumber(filteredCustomers.length)} / {formatNumber(matchedCustomers.length)} khách hàng
                    </div>
                  )}
                  {filteredCustomers.length === 0 && <p className="px-3 py-2 text-xs text-slate-400">Không tìm thấy khách hàng.</p>}
                  {filteredCustomers.map((customer) => (
                    <button
                      key={customer.id}
                      type="button"
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => selectCustomer(customer)}
                      className="flex w-full items-center justify-between gap-2 border-b border-slate-100 px-2.5 py-2 text-left hover:bg-sky-50"
                    >
                      <span className="min-w-0">
                        <span className="block truncate text-xs font-medium text-slate-800" title={customer.code}>
                          {formatCustomerCode(customer.code)} · {customer.name}
                        </span>
                        <span className="block truncate text-[10px] text-slate-500">
                          {customer.type}
                          {customer.salesRoute ? ` · Tuyến: ${customer.salesRoute}` : ""}
                          {customer.staffName ? ` · NVBH: ${customer.staffName}` : ""}
                        </span>
                      </span>
                      {customer.tier && <Badge variant="default">Tier {customer.tier}</Badge>}
                    </button>
                  ))}
                  {filteredCustomers.length < matchedCustomers.length && (
                    <button
                      type="button"
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => setCustomerVisibleCount((prev) => prev + 100)}
                      className="w-full bg-slate-50 px-3 py-1.5 text-center text-[11px] font-semibold text-sky-700 hover:bg-sky-50"
                    >
                      Xem thêm ({formatNumber(matchedCustomers.length - filteredCustomers.length)} khách hàng nữa)
                    </button>
                  )}
                </div>
              )}
            </div>
            <label className="text-[10px] font-semibold text-slate-600">Loại đơn
              <select value={orderType} onChange={(e) => changeOrderType(e.target.value)} className={cn(inputCls, "mt-0.5")}>
                {ORDER_TYPES.map((type) => <option key={type} value={type}>{type}</option>)}
              </select>
            </label>
            <div className="relative min-w-0 text-[10px] font-semibold text-slate-600">
              Tuyến
              <div className="relative mt-0.5">
                <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  value={salesRoute}
                  onChange={(e) => { setSalesRoute(e.target.value); setRouteSearching(true); setRouteOpen(true); }}
                  onFocus={() => { setRouteSearching(false); setRouteOpen(true); }}
                  onBlur={() => setTimeout(() => { setRouteOpen(false); setRouteSearching(false); }, 150)}
                  className={cn(inputCls, "pl-6 pr-6")}
                  placeholder={routeOptions.length > 0 ? `Chọn hoặc nhập tuyến (${routeOptions.length})` : "Tuyến bán hàng"}
                />
                {salesRoute && (
                  <button
                    type="button"
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => { setSalesRoute(""); setRouteSearching(false); setRouteOpen(true); }}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-red-600"
                    aria-label="Xóa tuyến"
                    title="Xóa tuyến"
                  >
                    <X size={12} />
                  </button>
                )}
              </div>
              {routeOpen && !loading && (
                <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-72 overflow-y-auto border border-slate-200 bg-white shadow-xl">
                  {filteredRoutes.length > 0 && (
                    <div className="sticky top-0 border-b border-slate-100 bg-slate-50 px-2.5 py-1 text-[10px] font-normal text-slate-500">
                      Hiển thị {filteredRoutes.length} / {routeOptions.length} tuyến
                    </div>
                  )}
                  {filteredRoutes.length === 0 ? (
                    <p className="px-2.5 py-2 text-[11px] font-normal text-slate-400">
                      {salesRoute.trim() ? `Dùng tuyến mới: "${salesRoute.trim()}"` : "Chưa có dữ liệu tuyến."}
                    </p>
                  ) : (
                    filteredRoutes.map((route) => (
                      <button
                        key={route.name}
                        type="button"
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => { setSalesRoute(route.name); setRouteSearching(false); setRouteOpen(false); }}
                        className={cn(
                          "flex w-full items-center justify-between gap-2 border-b border-slate-100 px-2.5 py-1.5 text-left hover:bg-sky-50",
                          salesRoute.trim() === route.name && "bg-sky-50/70"
                        )}
                      >
                        <span className="truncate text-xs font-medium text-slate-800">{route.name}</span>
                        <span className="shrink-0 text-[10px] font-normal text-slate-400">{route.customerCount} KH</span>
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>

            <div className="relative min-w-0 text-[10px] font-semibold text-slate-600">
              Mã NV đặt đơn
              <div className="relative mt-0.5">
                <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  value={staffCode}
                  onChange={(e) => {
                    const val = e.target.value;
                    changeStaffCode(val);
                    setStaffCodeSearching(true);
                    setStaffCodeOpen(true);
                    const exact = salesStaffOptions.find(
                      (emp) => emp.code.trim().toUpperCase() === val.trim().toUpperCase()
                    );
                    if (exact) setStaffName(exact.name);
                  }}
                  onFocus={() => { setStaffCodeSearching(false); setStaffCodeOpen(true); }}
                  onBlur={() => setTimeout(() => { setStaffCodeOpen(false); setStaffCodeSearching(false); }, 150)}
                  placeholder="Tìm mã hoặc tên NVBH"
                  className={cn(inputCls, "pl-6 pr-6")}
                />
                {(staffCode || staffName) && (
                  <button
                    type="button"
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => { clearSalesStaff(); setStaffCodeSearching(false); setStaffCodeOpen(true); }}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-red-600"
                    aria-label="Xóa NV đặt đơn"
                    title="Xóa NV đặt đơn"
                  >
                    <X size={12} />
                  </button>
                )}
              </div>
              {staffCodeOpen && !loading && (
                <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-72 overflow-y-auto border border-slate-200 bg-white shadow-xl">
                  {filteredStaffByCode.length > 0 && (
                    <div className="sticky top-0 border-b border-slate-100 bg-slate-50 px-2.5 py-1 text-[10px] font-normal text-slate-500">
                      Hiển thị {filteredStaffByCode.length} / {salesStaffOptions.length} nhân viên
                    </div>
                  )}
                  {filteredStaffByCode.length === 0 ? (
                    <p className="px-2.5 py-2 text-[11px] font-normal text-slate-400">Không tìm thấy nhân viên bán hàng.</p>
                  ) : (
                    filteredStaffByCode.map((emp) => (
                      <button
                        key={emp.code}
                        type="button"
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => selectSalesStaff(emp)}
                        className={cn(
                          "flex w-full items-center justify-between gap-2 border-b border-slate-100 px-2.5 py-1.5 text-left hover:bg-sky-50",
                          staffCode.trim().toUpperCase() === emp.code.trim().toUpperCase() && "bg-sky-50/70"
                        )}
                      >
                        <span className="min-w-0">
                          <span className="block truncate text-xs font-medium text-slate-800">
                            {emp.code} · {emp.name}
                            {emp.nickname ? ` (${emp.nickname})` : ""}
                          </span>
                          <span className="block truncate text-[10px] font-normal text-slate-500">
                            {emp.position || "Nhân viên"}
                            {emp.vinamilk_code ? ` · DMS: ${emp.vinamilk_code}` : ""}
                          </span>
                        </span>
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>

            <div className="relative min-w-0 text-[10px] font-semibold text-slate-600">
              Tên NV đặt đơn
              <div className="relative mt-0.5">
                <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  value={staffName}
                  onChange={(e) => { setStaffName(e.target.value); setStaffNameSearching(true); setStaffNameOpen(true); }}
                  onFocus={() => { setStaffNameSearching(false); setStaffNameOpen(true); }}
                  onBlur={() => setTimeout(() => { setStaffNameOpen(false); setStaffNameSearching(false); }, 150)}
                  placeholder="Tìm tên hoặc mã NVBH"
                  className={cn(inputCls, "pl-6 pr-6")}
                />
                {(staffCode || staffName) && (
                  <button
                    type="button"
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => { clearSalesStaff(); setStaffNameSearching(false); setStaffNameOpen(true); }}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-red-600"
                    aria-label="Xóa NV đặt đơn"
                    title="Xóa NV đặt đơn"
                  >
                    <X size={12} />
                  </button>
                )}
              </div>
              {staffNameOpen && !loading && (
                <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-72 overflow-y-auto border border-slate-200 bg-white shadow-xl">
                  {filteredStaffByName.length > 0 && (
                    <div className="sticky top-0 border-b border-slate-100 bg-slate-50 px-2.5 py-1 text-[10px] font-normal text-slate-500">
                      Hiển thị {filteredStaffByName.length} / {salesStaffOptions.length} nhân viên
                    </div>
                  )}
                  {filteredStaffByName.length === 0 ? (
                    <p className="px-2.5 py-2 text-[11px] font-normal text-slate-400">Không tìm thấy nhân viên bán hàng.</p>
                  ) : (
                    filteredStaffByName.map((emp) => (
                      <button
                        key={emp.code}
                        type="button"
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => selectSalesStaff(emp)}
                        className={cn(
                          "flex w-full items-center justify-between gap-2 border-b border-slate-100 px-2.5 py-1.5 text-left hover:bg-sky-50",
                          staffCode.trim().toUpperCase() === emp.code.trim().toUpperCase() && "bg-sky-50/70"
                        )}
                      >
                        <span className="min-w-0">
                          <span className="block truncate text-xs font-medium text-slate-800">
                            {emp.name}
                            {emp.nickname ? ` (${emp.nickname})` : ""}
                          </span>
                          <span className="block truncate text-[10px] font-normal text-slate-500">
                            {emp.code} · {emp.position || "Nhân viên"}
                            {emp.vinamilk_code ? ` · DMS: ${emp.vinamilk_code}` : ""}
                          </span>
                        </span>
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>

            <label className="text-[10px] font-semibold text-slate-600">Kho mặc định
              <select value={warehouseId ?? ""} onChange={(e) => setWarehouseId(Number(e.target.value))} className={cn(inputCls, "mt-0.5")}>
                {warehouses.map((warehouse) => <option key={warehouse.id} value={warehouse.id}>{warehouse.name}</option>)}
              </select>
            </label>

            <div className="relative min-w-0 text-[10px] font-semibold text-slate-600">
              Người giao
              {selectedDeliveryEmployee ? (
                <div className="mt-0.5 flex min-h-7 items-center gap-1.5 rounded border border-slate-300 bg-white px-2 text-xs">
                  <span className="shrink-0 font-semibold text-slate-800">{selectedDeliveryEmployee.code}</span>
                  <span className="min-w-0 flex-1 truncate font-normal text-slate-700">{selectedDeliveryEmployee.name}</span>
                  <button
                    type="button"
                    onClick={() => { clearDeliveryEmployee(); setDeliveryOpen(true); }}
                    className="shrink-0 text-slate-400 hover:text-red-600"
                    aria-label="Đổi nhân viên giao nhận"
                    title="Đổi nhân viên giao nhận"
                  >
                    <X size={13} />
                  </button>
                </div>
              ) : (
                <div className="relative mt-0.5">
                  <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                  <input
                    value={deliveryQuery}
                    onChange={(e) => { setDeliveryQuery(e.target.value); setDeliveryOpen(true); }}
                    onFocus={() => setDeliveryOpen(true)}
                    onBlur={() => setTimeout(() => setDeliveryOpen(false), 150)}
                    placeholder="Nhập mã hoặc tên NV giao nhận"
                    className={cn(inputCls, "pl-6")}
                  />
                </div>
              )}
              {deliveryOpen && !loading && !selectedDeliveryEmployee && (
                <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-72 overflow-y-auto border border-slate-200 bg-white shadow-xl">
                  {filteredDeliveryEmployees.length > 0 && (
                    <div className="sticky top-0 border-b border-slate-100 bg-slate-50 px-2.5 py-1 text-[10px] font-normal text-slate-500">
                      Hiển thị {filteredDeliveryEmployees.length} / {deliveryEmployees.length} nhân viên
                    </div>
                  )}
                  {filteredDeliveryEmployees.length === 0 ? (
                    <p className="px-2.5 py-2 text-[11px] font-normal text-slate-400">Không tìm thấy nhân viên giao nhận.</p>
                  ) : (
                    filteredDeliveryEmployees.map((emp) => (
                      <button
                        key={emp.code}
                        type="button"
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => selectDeliveryEmployee(emp)}
                        className="flex w-full items-center justify-between gap-2 border-b border-slate-100 px-2.5 py-1.5 text-left hover:bg-sky-50"
                      >
                        <span className="min-w-0">
                          <span className="block truncate text-xs font-medium text-slate-800">
                            {emp.code} · {emp.name}
                            {emp.nickname ? ` (${emp.nickname})` : ""}
                          </span>
                          <span className="block truncate text-[10px] font-normal text-slate-500">
                            {emp.position || "Nhân viên"}
                          </span>
                        </span>
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>

            <label className="text-[10px] font-semibold text-slate-600">Diễn giải
              <input value={note} onChange={(e) => setNote(e.target.value)} className={cn(inputCls, "mt-0.5")} />
            </label>
            <label className="text-[10px] font-semibold text-slate-600">Người lập
              <input readOnly value={createdBy} className={cn(inputCls, "mt-0.5 bg-slate-50")} />
            </label>
          </div>
        </section>

        <div className="grid min-w-0 grid-cols-1 xl:grid-cols-[minmax(0,2.1fr)_minmax(330px,1fr)]">
          <section className="min-w-0 border-b border-slate-200 xl:border-b-0 xl:border-r">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2">
              <h2 className="text-[11px] font-bold text-sky-800">DANH SÁCH SẢN PHẨM ĐẶT HÀNG</h2>
              <span className="text-[10px] text-slate-500">Kho: {warehouses.find((warehouse) => warehouse.id === warehouseId)?.name ?? "—"}</span>
            </div>
            {stockError && <p className="px-3 pt-2 text-[10px] text-red-600">{stockError}</p>}
            {stockLoading && <p className="px-3 pt-2 text-[10px] text-slate-500">Đang tải tồn kho...</p>}
            <div className="relative border-b border-slate-100 px-3 py-2">
              <Search size={13} className="absolute left-5 top-1/2 -translate-y-1/2 text-slate-400" />
              <input
                value={productQuery}
                onChange={(e) => { setProductQuery(e.target.value); setProductVisibleCount(100); setProductOpen(true); }}
                onFocus={() => { setProductVisibleCount(100); setProductOpen(true); }}
                onBlur={() => setTimeout(() => setProductOpen(false), 150)}
                placeholder={loading ? "Đang tải sản phẩm..." : `Tìm mã SKU hoặc tên trong ${formatNumber(products.length)} sản phẩm`}
                className="w-full rounded border border-slate-300 py-1.5 pl-7 pr-2 text-xs focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              />
              {productOpen && !loading && (
                <div
                  className="absolute left-3 right-3 top-full z-30 max-h-80 overflow-y-auto border border-slate-200 bg-white shadow-xl"
                  onScroll={(e) => {
                    const el = e.currentTarget;
                    if (
                      filteredProducts.length < matchedProducts.length &&
                      el.scrollTop + el.clientHeight >= el.scrollHeight - 80
                    ) {
                      setProductVisibleCount((prev) => prev + 100);
                    }
                  }}
                >
                  {pickError && <p className="px-3 py-2 text-xs text-red-600">{pickError}</p>}
                  {matchedProducts.length > 0 && (
                    <div className="sticky top-0 border-b border-slate-100 bg-slate-50 px-3 py-1 text-[10px] font-normal text-slate-500">
                      Hiển thị {formatNumber(filteredProducts.length)} / {formatNumber(matchedProducts.length)} sản phẩm
                    </div>
                  )}
                  {filteredProducts.length === 0 && <p className="px-3 py-3 text-xs text-slate-400">Không tìm thấy sản phẩm.</p>}
                  {filteredProducts.map((product) => {
                    const stock = stockOf(product.nppCode);
                    return (
                      <button
                        key={product.id}
                        type="button"
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => addProduct(product)}
                        className="flex w-full items-center justify-between gap-3 border-b border-slate-100 px-3 py-2 text-left hover:bg-sky-50"
                      >
                        <span className="min-w-0">
                          <span className="block truncate text-xs font-semibold text-slate-800">{product.sku} · {product.name}</span>
                          <span className="block truncate text-[10px] text-slate-500">{product.unit || "—"} · {product.supplier || "Không rõ hãng"}</span>
                          <span className="block truncate text-[10px] text-slate-500">
                            Mã NPP: {product.nppCode} ·{" "}
                            {product.boxesPerCarton > 1
                              ? `Quy cách: ${formatNumber(product.boxesPerCarton)} đơn vị/thùng`
                              : <span className="font-semibold text-amber-700">⚠ Chưa ĐK quy cách</span>}
                            {" "}· Tồn khả dụng: {stockLoading ? "đang tải" : stockError ? "lỗi tải" : stock == null ? "—" : `${formatNumber(stock)} ${product.unit || "đơn vị"}`}
                          </span>
                        </span>
                        <span className="shrink-0 text-xs font-medium text-slate-700">{formatVNDFull(product.basePrice)}</span>
                      </button>
                    );
                  })}
                  {filteredProducts.length < matchedProducts.length && (
                    <button
                      type="button"
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => setProductVisibleCount((prev) => prev + 100)}
                      className="w-full bg-slate-50 px-3 py-1.5 text-center text-[11px] font-semibold text-sky-700 hover:bg-sky-50"
                    >
                      Xem thêm ({formatNumber(matchedProducts.length - filteredProducts.length)} sản phẩm nữa)
                    </button>
                  )}
                </div>
              )}
            </div>

            <div className="overflow-x-auto">
              <table className="w-full min-w-[766px] border-collapse text-left">
                <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <th className="w-8 px-2 py-2 text-center">TT</th>
                    <th className="min-w-[180px] px-2 py-2">Tên SP</th>
                    <th className="w-[168px] px-2 py-2 text-center" title="Sản phẩm có quy cách sẽ tách ô Thùng và Hộp; sản phẩm chưa đăng ký quy cách chỉ nhập số lượng theo đơn vị">Thùng / Hộp</th>
                    <th className="w-[92px] px-2 py-2 text-right">Đơn giá</th>
                    <th className="w-[100px] px-2 py-2 text-right">Thành tiền</th>
                    <th className="w-[88px] px-2 py-2 text-right">Chiết khấu</th>
                    <th className="w-[66px] px-2 py-2 text-center">%</th>
                    <th className="w-[76px] px-2 py-2 text-center">Tồn</th>
                    <th className="w-8 px-1 py-2" />
                  </tr>
                </thead>
                <tbody className="text-[11px]">
                  {lines.length === 0 ? (
                    <tr><td colSpan={9} className="px-3 py-7 text-center text-xs text-slate-400">Chưa có sản phẩm. Tìm SKU ở phía trên để thêm vào đơn.</td></tr>
                  ) : lines.map((line, index) => {
                    const stock = stockOf(line.nppCode);
                    const over = stock != null && line.quantity + line.promoQuantity > stock;
                    const percentage = lineValue(line) > 0 ? Math.min(100, line.discountAmount / lineValue(line) * 100) : 0;
                    return (
                      <tr key={line.productCode} className="border-b border-slate-100 even:bg-amber-50/40 hover:bg-sky-50/50">
                        <td className="px-2 py-1.5 text-center text-slate-500">{index + 1}</td>
                        <td className="px-2 py-1.5">
                          <p className="truncate font-medium text-slate-800" title={line.productName}>{line.productName}</p>
                          <p className="truncate text-[10px] text-slate-500">{line.productCode}</p>
                        </td>
                        <td className="px-2 py-1.5">
                          {line.boxesPerCarton > 1 ? (
                            <div className="grid grid-cols-2 gap-1" title={`${line.boxesPerCarton} ${line.unit || "đơn vị"}/thùng`}>
                              <label className="flex min-w-0 items-center gap-1 text-[9px] text-slate-500">
                                Thùng
                                <input
                                  aria-label={`Số thùng ${line.productCode}`}
                                  type="number"
                                  min={0}
                                  step={1}
                                  value={line.cartons}
                                  onChange={(event) => updateLine(index, { cartons: Math.max(0, Number(event.target.value) || 0) })}
                                  className={cn("w-full min-w-0 rounded border px-1 py-1 text-center text-[11px] focus:outline-none focus:ring-1 focus:ring-sky-500", over ? "border-red-300 bg-red-50 text-red-700" : "border-slate-300 bg-white")}
                                />
                              </label>
                              <label className="flex min-w-0 items-center gap-1 text-[9px] text-slate-500">
                                <span className="shrink-0">Hộp</span>
                                <input
                                  aria-label={`Số hộp lẻ ${line.productCode}`}
                                  type="number"
                                  min={0}
                                  max={line.boxesPerCarton - 1}
                                  step={1}
                                  value={line.boxes}
                                  onChange={(event) => updateLine(index, { boxes: Math.max(0, Number(event.target.value) || 0) })}
                                  className={cn("w-full min-w-0 rounded border px-1 py-1 text-center text-[11px] focus:outline-none focus:ring-1 focus:ring-sky-500", over ? "border-red-300 bg-red-50 text-red-700" : "border-slate-300 bg-white")}
                                />
                              </label>
                            </div>
                          ) : (
                            <div>
                              <input
                                aria-label={`Số lượng ${line.unit || "đơn vị"} ${line.productCode}`}
                                type="number"
                                min={0}
                                step={1}
                                value={line.quantity}
                                onChange={(event) => updateLineQuantity(index, Number(event.target.value) || 0)}
                                className={cn("w-full rounded border px-1.5 py-1 text-center text-[11px] focus:outline-none focus:ring-1 focus:ring-sky-500", over ? "border-red-300 bg-red-50 text-red-700" : "border-slate-300 bg-white")}
                              />
                              <div className="mt-0.5 text-center text-[9px] font-semibold text-amber-700" role="note">
                                ⚠ Chưa ĐK quy cách
                              </div>
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          <input
                            aria-label={`Đơn giá ${line.productCode}`}
                            type={isEditMode ? "number" : "text"}
                            min={0}
                            step="any"
                            value={isEditMode ? line.price : formatUnitPrice(line.price, 2)}
                            readOnly={!isEditMode}
                            onChange={(event) => updateLine(index, { price: Math.max(0, Number(event.target.value) || 0) })}
                            className={cn(
                              "w-full rounded border px-1.5 py-1 text-right text-[11px] focus:border-sky-500 focus:outline-none",
                              isEditMode
                                ? "border-slate-300"
                                : "cursor-not-allowed border-slate-200 bg-slate-100 text-slate-700",
                            )}
                            title={isEditMode
                              ? "Đơn giá theo 1 đơn vị lẻ (gói/hộp/vỉ)"
                              : "Đơn giá DMS theo 1 đơn vị lẻ; không thể chỉnh sửa khi tạo đơn"}
                          />
                          {line.boxesPerCarton > 1 && (
                            <div className="mt-0.5 text-right text-[9px] tabular-nums text-slate-400">
                              = {formatNumber(Math.round(line.price * line.boxesPerCarton))} đ/T
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-right font-medium text-slate-700">{formatVNDFull(lineValue(line))}</td>
                        <td className="px-2 py-1.5">
                          <input
                            aria-label={`Chiết khấu ${line.productCode}`}
                            type="number"
                            min={0}
                            step={100}
                            value={line.discountAmount}
                            readOnly={orderType === "001-Xuất hàng" && line.promotionId != null}
                            onChange={(event) => updateLine(index, { discountAmount: Math.max(0, Number(event.target.value) || 0) })}
                            className="w-full rounded border border-slate-300 px-1.5 py-1 text-right text-[11px] focus:border-sky-500 focus:outline-none read-only:bg-slate-100"
                          />
                        </td>
                        <td className="px-2 py-1.5">
                          <input
                            aria-label={`Phần trăm chiết khấu ${line.productCode}`}
                            type="number"
                            min={0}
                            max={100}
                            step={0.1}
                            value={Number(percentage.toFixed(1))}
                            readOnly={orderType === "001-Xuất hàng" && line.promotionId != null}
                            onChange={(event) => updateLine(index, { discountAmount: Math.max(0, lineValue(line) * Math.min(100, Number(event.target.value) || 0) / 100) })}
                            className="w-full rounded border border-slate-300 px-1 py-1 text-center text-[11px] focus:border-sky-500 focus:outline-none read-only:bg-slate-100"
                          />
                        </td>
                        <td className={cn("px-2 py-1.5 text-center font-medium", over ? "text-red-600" : "text-emerald-700")}>{stock == null ? "—" : formatNumber(stock)}</td>
                        <td className="px-1 py-1.5">
                          <button type="button" onClick={() => removeLine(index)} className="rounded p-1 text-slate-400 hover:bg-red-50 hover:text-red-600" aria-label={`Xóa ${line.productName}`}>
                            <Trash2 size={13} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
                {lines.length > 0 && (
                  <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <td colSpan={4} className="px-2 py-2 text-right">Tổng tiền ({lines.length} dòng)</td>
                      <td className="px-2 py-2 text-right">{formatVNDFull(subtotal)}</td>
                      <td className="px-2 py-2 text-right text-red-600">-{formatVNDFull(totalDiscount)}</td>
                      <td colSpan={3} />
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>
          </section>

          <section className="flex min-w-0 flex-col">
            <div className="flex items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2">
              <h2 className="text-[11px] font-bold text-sky-800">DANH SÁCH KHUYẾN MẠI</h2>
              <button
                type="button"
                onClick={loadPromotions}
                disabled={loadingPromotions || orderType !== "001-Xuất hàng"}
                className="inline-flex items-center gap-1 text-[10px] font-medium text-sky-700 hover:text-sky-900 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {loadingPromotions ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                {promotionsLoaded ? "Tải lại" : "Tải khuyến mại"}
              </button>
            </div>
            {promotionError && <p role="alert" className="border-b border-red-100 bg-red-50 px-2 py-1.5 text-[10px] text-red-700">{promotionError}</p>}
            {!selectedCustomer && <p className="px-2 py-2 text-[10px] text-slate-400">Chọn khách hàng để tải khuyến mại.</p>}
            {selectedCustomer && !promotionsLoaded && !promotionError && <p className="px-2 py-2 text-[10px] text-slate-400">Nhấn “Tải khuyến mại” để xem chương trình áp dụng.</p>}
            <div className="overflow-x-auto">
              <table className="w-full min-w-[340px] border-collapse text-left">
                <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <th className="min-w-[132px] px-2 py-2">Tên chương trình</th>
                    <th className="min-w-[100px] px-2 py-2">Sản phẩm</th>
                    <th className="w-12 px-2 py-2 text-center">SL KM</th>
                    <th className="w-[72px] px-2 py-2 text-right">Tiền CK</th>
                  </tr>
                </thead>
                <tbody className="text-[10px]">
                  {lines.length === 0 ? (
                    <tr><td colSpan={4} className="px-2 py-6 text-center text-slate-400">Khuyến mại sẽ hiển thị theo sản phẩm trong đơn.</td></tr>
                  ) : lines.map((line, index) => {
                    const eligiblePromotions = getQualifyingPromotions(line, lines);
                    const selectedPromotion = promotions.find((promotion) => promotion.id === line.promotionId);
                    const reward = selectedPromotion ? getPromotionReward(selectedPromotion, line) : null;
                    const rewardGroups = reward?.products.reduce<PromotionRewardLine[][]>((groups, product) => {
                      (groups[product.groupIndex] ??= []).push(product);
                      return groups;
                    }, []) ?? [];
                    return (
                      <tr key={line.productCode} className="border-b border-slate-100">
                        <td className="px-2 py-1.5">
                          <select
                            aria-label={`Chương trình khuyến mại ${line.productCode}`}
                            value={line.promotionId ?? ""}
                            onChange={(event) => applyPromotion(index, event.target.value ? Number(event.target.value) : null)}
                            disabled={orderType !== "001-Xuất hàng" || !promotionsLoaded}
                            className="w-full min-w-0 rounded border border-slate-300 bg-white px-1 py-1 text-[10px] disabled:bg-slate-100"
                          >
                            <option value="">{promotionsLoaded ? "Không áp dụng" : "Chưa tải CTKM"}</option>
                            {eligiblePromotions.map((promotion) => <option key={promotion.id} value={promotion.id}>{promotion.code} - {promotion.name}</option>)}
                          </select>
                        </td>
                        <td className="px-2 py-1.5">
                          {line.promotionId == null ? (
                            <span className="text-slate-400">Chưa áp dụng</span>
                          ) : rewardGroups.length > 0 ? (
                            <div className="space-y-1">
                              {rewardGroups.map((group, groupIndex) => (
                                <p key={groupIndex} className="text-[9px] text-slate-700">
                                  {groupIndex > 0 && <span className="font-bold text-slate-400">VÀ </span>}
                                  {group.map((product, optionIndex) => (
                                    <span key={product.productId}>
                                      {optionIndex > 0 && <span className="font-bold text-red-600"> HOẶC </span>}
                                      <span title={`${product.sku} · ${product.productName}`}>
                                        {product.sku} · {product.productName} ({formatNumber(product.quantity)} {product.unit === "CARTON" ? "thùng" : "hộp"})
                                      </span>
                                    </span>
                                  ))}
                                </p>
                              ))}
                            </div>
                          ) : (
                            <span className="text-slate-400">
                              {selectedPromotion?.rules.some((rule) => rule.reward_type === "FREE_QUANTITY")
                                ? "Chưa đăng ký sản phẩm quà tặng"
                                : "Ưu đãi theo sản phẩm áp dụng"}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          <input
                            type="number"
                            min={0}
                            step="any"
                            aria-label={`Số lượng khuyến mại ${line.productCode}`}
                            value={line.promoQuantity}
                            onChange={(event) =>
                              updateLine(index, {
                                promoQuantity: Math.max(0, Number(event.target.value) || 0),
                              })
                            }
                            className="w-16 rounded border border-slate-300 bg-white px-1.5 py-0.5 text-center text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                            title="Nhập hoặc chỉnh sửa trực tiếp số lượng khuyến mãi"
                          />
                        </td>
                        <td className="px-2 py-1.5 text-right">
                          <input
                            type="number"
                            min={0}
                            step="any"
                            aria-label={`Tiền chiết khấu ${line.productCode}`}
                            value={line.discountAmount}
                            onChange={(event) =>
                              updateLine(index, {
                                discountAmount: Math.max(0, Number(event.target.value) || 0),
                              })
                            }
                            className="w-24 rounded border border-slate-300 bg-white px-1.5 py-0.5 text-right text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                            title="Nhập hoặc chỉnh sửa trực tiếp tiền chiết khấu"
                          />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
                <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px]">
                  <tr>
                    <td colSpan={2} className="px-2 py-2 font-semibold text-slate-600">Tổng tiền (chưa trừ thuế)</td>
                    <td colSpan={2} className="px-2 py-2 text-right font-bold text-slate-800">{formatVNDFull(total)}</td>
                  </tr>
                </tfoot>
              </table>
            </div>
            <div className="mt-auto flex items-center justify-between border-t border-slate-200 px-3 py-2 text-[10px]">
              <span className="text-slate-500">Phải thanh toán = Tổng tiền - Chiết khấu</span>
              <span className="font-bold text-sky-800">{formatVNDFull(total)}</span>
            </div>
          </section>
        </div>
      </div>

      <footer className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
        <p className="hidden text-[10px] text-slate-500 sm:block">Tồn và số lượng quy đổi theo đơn vị cơ sở. Mã đơn: TC-YYMMDD-###.</p>
        <div className="ml-auto flex items-center gap-2">
          <button type="button" onClick={() => onClose ? onClose() : router.push("/sales/orders")} className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-800">
            Đóng
          </button>
          <button
            type="button"
            onClick={handleSubmit}
            disabled={!selectedCustomer || lines.length === 0 || submitting || Boolean(editBlockedReason)}
            className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
          >
            {submitting ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
            {isEditMode ? "Cập nhật đơn (F9)" : "Lưu đơn (F9)"}
          </button>
        </div>
      </footer>
    </div>
  );
}
