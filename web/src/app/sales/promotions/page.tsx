"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { CheckCircle2, Gift, Loader2, Plus, RefreshCw, Search, X } from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import { useDistributorContext } from "@/lib/distributor-context";
import { usePermission } from "@/lib/permissions";

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

type ProductOption = {
  id: number;
  distributor_sku: string;
  distributor_product_name: string;
  unit: string;
  supplier: string;
  unit_price: number;
  boxes_per_carton: number;
};

type StoreOption = {
  id: number;
  code: string;
  name: string;
  status?: string;
};

type RewardDetail = {
  product_id: string;
  quantity: string;
  unit: "CARTON" | "BOX";
};

type RuleForm = {
  triggerType: "QUANTITY" | "AMOUNT";
  minQuantity: string;
  maxQuantity: string;
  quantityUnit: "CARTON" | "BOX";
  minAmount: string;
  maxAmount: string;
  rewardType: "FREE_QUANTITY" | "DISCOUNT_AMOUNT" | "DISCOUNT_PERCENT";
  rewardValue: string;
  rewardUnit: "CARTON" | "BOX";
};

type PromotionForm = {
  name: string;
  description: string;
  startDate: string;
  endDate: string;
  targetScope: "ALL" | "CUSTOMER_TYPE" | "STORES";
  customerType: "DISTRIBUTOR" | "WHOLESALE" | "HORECA" | "RETAIL";
  productScope: "SELECTED" | "SUPPLIER";
  supplier: string;
  selectedProductIds: number[];
  selectedStoreIds: number[];
  rule: RuleForm;
};

type PromotionRuleView = {
  trigger_type: "QUANTITY" | "AMOUNT";
  min_quantity: number | null;
  quantity_unit: "CARTON" | "BOX";
  min_amount: number | null;
  reward_type: "FREE_QUANTITY" | "DISCOUNT_AMOUNT" | "DISCOUNT_PERCENT";
  reward_value: number;
  reward_unit: "CARTON" | "BOX";
  reward_product_details: Array<Array<{ product_id: number; quantity: number; unit: "CARTON" | "BOX" }>>;
};

type PromotionRecord = {
  id: number;
  code: string;
  name: string;
  start_date: string;
  end_date: string;
  is_active: boolean;
  is_locked: boolean;
  target_scope: "ALL" | "CUSTOMER_TYPE" | "STORES";
  customer_type: string | null;
  product_scope: "SELECTED" | "SUPPLIER";
  supplier: string | null;
  product_ids: number[];
  store_ids: number[];
  rules: PromotionRuleView[];
};

function localDate(offsetDays = 0) {
  const value = new Date();
  value.setDate(value.getDate() + offsetDays);
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
}

function newPromotionForm(): PromotionForm {
  return {
    name: "",
    description: "",
    startDate: localDate(),
    endDate: localDate(30),
    targetScope: "ALL",
    customerType: "RETAIL",
    productScope: "SELECTED",
    supplier: "",
    selectedProductIds: [],
    selectedStoreIds: [],
    rule: {
      triggerType: "QUANTITY",
      minQuantity: "1",
      maxQuantity: "",
      quantityUnit: "CARTON",
      minAmount: "",
      maxAmount: "",
      rewardType: "FREE_QUANTITY",
      rewardValue: "1",
      rewardUnit: "BOX",
    },
  };
}

function formatDate(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString("vi-VN");
}

async function responseError(response: Response, fallback: string) {
  const payload = await response.json().catch(() => ({})) as { detail?: string | Array<{ msg?: string }> };
  if (typeof payload.detail === "string") return payload.detail;
  if (Array.isArray(payload.detail)) return payload.detail.map((item) => item.msg).filter(Boolean).join("; ") || fallback;
  return fallback;
}

export default function PromotionsPage() {
  const { can, isAdmin } = usePermission();
  const { effectiveDistributorId, effectiveDistributor } = useDistributorContext();
  const [promotions, setPromotions] = useState<PromotionRecord[]>([]);
  const [products, setProducts] = useState<ProductOption[]>([]);
  const [stores, setStores] = useState<StoreOption[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [toast, setToast] = useState("");
  const [form, setForm] = useState<PromotionForm>(newPromotionForm);
  const [rewardDetails, setRewardDetails] = useState<RewardDetail[]>([]);
  const [productSearch, setProductSearch] = useState("");
  const [rewardSearch, setRewardSearch] = useState("");
  const [storeSearch, setStoreSearch] = useState("");

  const loadData = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try {
      const params = new URLSearchParams();
      if (effectiveDistributorId !== null) params.set("distributor_id", String(effectiveDistributorId));
      const productParams = new URLSearchParams(params);
      const storeParams = new URLSearchParams(params);
      storeParams.set("limit", "5000");
      storeParams.set("status", "active");
      const promotionQuery = params.toString();
      const productQuery = productParams.toString();
      const [promotionResponse, productResponse, storeResponse] = await Promise.all([
        apiFetch(`${API_URL}/promotions${promotionQuery ? `?${promotionQuery}` : ""}`),
        apiFetch(`${API_URL}/product-groups/distributor-products/options${productQuery ? `?${productQuery}` : ""}`),
        apiFetch(`${API_URL}/stores/?${storeParams.toString()}`),
      ]);
      if (!promotionResponse.ok) throw new Error(await responseError(promotionResponse, "Không tải được chương trình khuyến mãi."));
      if (!productResponse.ok) throw new Error(await responseError(productResponse, "Không tải được sản phẩm DMS."));
      if (!storeResponse.ok) throw new Error(await responseError(storeResponse, "Không tải được danh sách cửa hàng."));
      const [promotionRows, productRows, storeRows] = await Promise.all([
        promotionResponse.json() as Promise<PromotionRecord[]>,
        productResponse.json() as Promise<ProductOption[]>,
        storeResponse.json() as Promise<StoreOption[]>,
      ]);
      setPromotions(Array.isArray(promotionRows) ? promotionRows : []);
      setProducts(Array.isArray(productRows) ? productRows : []);
      setStores(Array.isArray(storeRows) ? storeRows.filter((store) => store.status !== "inactive") : []);
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : "Không thể tải dữ liệu khuyến mãi.");
    } finally {
      setLoading(false);
    }
  }, [effectiveDistributorId]);

  useEffect(() => {
    void Promise.resolve().then(loadData);
  }, [loadData]);

  const productById = useMemo(() => new Map(products.map((product) => [product.id, product])), [products]);
  const suppliers = useMemo(
    () => Array.from(new Set(products.map((product) => product.supplier.trim()).filter(Boolean))).sort((a, b) => a.localeCompare(b, "vi")),
    [products],
  );
  const matchingProducts = products.filter((product) => {
    const query = productSearch.trim().toLocaleLowerCase("vi");
    const matchesSearch = !query || `${product.distributor_sku} ${product.distributor_product_name}`.toLocaleLowerCase("vi").includes(query);
    return matchesSearch && (form.productScope !== "SUPPLIER" || !form.supplier || product.supplier === form.supplier);
  });
  const matchingRewardProducts = products.filter((product) => {
    const query = rewardSearch.trim().toLocaleLowerCase("vi");
    return !query || `${product.distributor_sku} ${product.distributor_product_name}`.toLocaleLowerCase("vi").includes(query);
  });
  const matchingStores = stores.filter((store) => {
    const query = storeSearch.trim().toLocaleLowerCase("vi");
    return !query || `${store.code} ${store.name}`.toLocaleLowerCase("vi").includes(query);
  });

  function updateForm(patch: Partial<PromotionForm>) {
    setForm((previous) => ({ ...previous, ...patch }));
  }

  function toggleProduct(productId: number) {
    setForm((previous) => ({
      ...previous,
      selectedProductIds: previous.selectedProductIds.includes(productId)
        ? previous.selectedProductIds.filter((id) => id !== productId)
        : [...previous.selectedProductIds, productId],
    }));
  }

  function toggleStore(storeId: number) {
    setForm((previous) => ({
      ...previous,
      selectedStoreIds: previous.selectedStoreIds.includes(storeId)
        ? previous.selectedStoreIds.filter((id) => id !== storeId)
        : [...previous.selectedStoreIds, storeId],
    }));
  }

  function addRewardDetail() {
    setRewardDetails((previous) => [...previous, { product_id: "", quantity: "1", unit: "BOX" }]);
  }

  function updateRewardDetail(index: number, patch: Partial<RewardDetail>) {
    setRewardDetails((previous) => previous.map((item, itemIndex) => itemIndex === index ? { ...item, ...patch } : item));
  }

  function openCreateForm() {
    setForm(newPromotionForm());
    setRewardDetails([]);
    setProductSearch("");
    setRewardSearch("");
    setStoreSearch("");
    setFormError("");
    setFormOpen(true);
  }

  async function savePromotion() {
    setFormError("");
    if (!form.name.trim()) {
      setFormError("Vui lòng nhập tên chương trình khuyến mãi.");
      return;
    }
    if (!form.startDate || !form.endDate || form.endDate < form.startDate) {
      setFormError("Ngày kết thúc phải sau hoặc bằng ngày bắt đầu.");
      return;
    }
    if (form.productScope === "SELECTED" && form.selectedProductIds.length === 0) {
      setFormError("Vui lòng chọn ít nhất một sản phẩm áp dụng.");
      return;
    }
    if (form.productScope === "SUPPLIER" && !form.supplier) {
      setFormError("Vui lòng chọn nhà cung cấp.");
      return;
    }
    if (form.targetScope === "STORES" && form.selectedStoreIds.length === 0) {
      setFormError("Vui lòng chọn ít nhất một cửa hàng áp dụng.");
      return;
    }
    if (form.rule.triggerType === "QUANTITY" && Number(form.rule.minQuantity) < 1) {
      setFormError("Số lượng tối thiểu phải lớn hơn 0.");
      return;
    }
    if (form.rule.triggerType === "AMOUNT" && Number(form.rule.minAmount) <= 0) {
      setFormError("Giá trị tối thiểu phải lớn hơn 0.");
      return;
    }
    if (form.rule.rewardType === "FREE_QUANTITY" && (!Number.isInteger(Number(form.rule.rewardValue)) || Number(form.rule.rewardValue) < 1)) {
      setFormError("Số lượng khuyến mãi phải là số nguyên dương.");
      return;
    }
    const selectedRewardDetails = rewardDetails.filter((item) => item.product_id);
    if (selectedRewardDetails.some((item) => Number(item.quantity) < 1 || !Number.isInteger(Number(item.quantity)))) {
      setFormError("Số lượng của từng sản phẩm khuyến mãi phải là số nguyên dương.");
      return;
    }
    const productIds = form.productScope === "SELECTED" ? form.selectedProductIds : [];
    const rewardProductIds = selectedRewardDetails.map((item) => Number(item.product_id));
    if (new Set(rewardProductIds).size !== rewardProductIds.length) {
      setFormError("Không được chọn trùng sản phẩm khuyến mãi.");
      return;
    }
    const rule = form.rule;
    const payload = {
      name: form.name.trim(),
      description: form.description.trim() || null,
      start_date: `${form.startDate}T00:00:00`,
      end_date: `${form.endDate}T23:59:59`,
      is_active: true,
      promotion_type: "ORDER",
      promotion_kind: "GENERAL",
      target_scope: form.targetScope,
      customer_type: form.targetScope === "CUSTOMER_TYPE" ? form.customerType : null,
      store_ids: form.targetScope === "STORES" ? form.selectedStoreIds : [],
      vat_rate: 0,
      product_scope: form.productScope,
      supplier: form.productScope === "SUPPLIER" ? form.supplier : null,
      applied_quantity_unit: "STANDARD",
      minimum_product_quantity: 1,
      product_ids: productIds,
      product_min_quantities: Object.fromEntries(productIds.map((id) => [id, 1])),
      rules: [{
        trigger_type: rule.triggerType,
        min_quantity: rule.triggerType === "QUANTITY" ? Number(rule.minQuantity) : null,
        max_quantity: rule.triggerType === "QUANTITY" && rule.maxQuantity ? Number(rule.maxQuantity) : null,
        quantity_unit: rule.quantityUnit,
        min_amount: rule.triggerType === "AMOUNT" ? Number(rule.minAmount) : null,
        max_amount: rule.triggerType === "AMOUNT" && rule.maxAmount ? Number(rule.maxAmount) : null,
        reward_type: rule.rewardType,
        reward_value: Number(rule.rewardValue),
        reward_unit: rule.rewardUnit,
        reward_product_operator: "AND",
        reward_product_details: rule.rewardType === "FREE_QUANTITY"
          ? selectedRewardDetails.map((item) => [{
              product_id: Number(item.product_id),
              quantity: Number(item.quantity),
              unit: item.unit,
            }])
          : [],
      }],
    };
    const params = new URLSearchParams();
    if (effectiveDistributorId !== null) params.set("distributor_id", String(effectiveDistributorId));
    const promotionQuery = params.toString();
    setSaving(true);
    try {
      const response = await apiFetch(`${API_URL}/promotions${promotionQuery ? `?${promotionQuery}` : ""}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error(await responseError(response, "Không thể tạo chương trình khuyến mãi."));
      setFormOpen(false);
      setToast("Đã tạo chương trình khuyến mãi.");
      await loadData();
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "Không thể tạo chương trình khuyến mãi.");
    } finally {
      setSaving(false);
    }
  }

  const targetLabel = (promotion: PromotionRecord) => {
    if (promotion.target_scope === "CUSTOMER_TYPE") return promotion.customer_type || "Theo loại khách hàng";
    if (promotion.target_scope === "STORES") return `${promotion.store_ids.length} cửa hàng`;
    return "Tất cả khách hàng";
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="Chương trình khuyến mãi"
        subtitle={`Quản lý CTKM theo sản phẩm, đơn vị tính và thời gian áp dụng${effectiveDistributor ? ` · ${effectiveDistributor.name}` : ""}`}
        actions={
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => void loadData()} className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50">
              <RefreshCw size={13} className={loading ? "animate-spin" : ""} /> Tải lại
            </button>
            {can("sales.promotions", "create") && (
              <button type="button" onClick={openCreateForm} className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700">
                <Plus size={14} /> Tạo CTKM
              </button>
            )}
          </div>
        }
      />

      {toast && (
        <div role="status" className="flex items-center justify-between rounded border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
          <span>{toast}</span>
          <button type="button" onClick={() => setToast("")} aria-label="Đóng thông báo"><X size={14} /></button>
        </div>
      )}
      {loadError && <div role="alert" className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">{loadError}</div>}
      {!isAdmin && (
        <p className="rounded border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          Chỉ Admin được tạo và quản lý chương trình khuyến mãi.
        </p>
      )}

      <div className="overflow-hidden border border-slate-300 bg-white shadow-sm">
        <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50 px-3 py-2">
          <h2 className="text-[11px] font-bold uppercase tracking-wide text-slate-700">Danh sách CTKM</h2>
          <span className="text-[10px] text-slate-500">{formatNumber(promotions.length)} chương trình</span>
        </div>
        {loading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-xs text-slate-500"><Loader2 size={14} className="animate-spin" /> Đang tải CTKM...</div>
        ) : promotions.length === 0 ? (
          <p className="py-10 text-center text-xs text-slate-500">Chưa có chương trình khuyến mãi.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[900px] border-collapse text-left text-xs">
              <thead className="bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
                <tr>
                  <th className="px-3 py-2">Mã CTKM</th>
                  <th className="px-3 py-2">Tên CTKM</th>
                  <th className="px-3 py-2">Sản phẩm khuyến mại</th>
                  <th className="px-3 py-2">Đối tượng</th>
                  <th className="px-3 py-2">Thời gian</th>
                  <th className="px-3 py-2">Trạng thái</th>
                </tr>
              </thead>
              <tbody>
                {promotions.map((promotion) => {
                  const rewards = promotion.rules.flatMap((rule) => rule.reward_product_details ?? [])
                    .flatMap((group) => group.map((item) => {
                      const product = productById.get(item.product_id);
                      return `${product?.distributor_product_name || product?.distributor_sku || `SP #${item.product_id}`} · ${item.quantity} ${item.unit === "CARTON" ? "thùng" : "hộp"}`;
                    }));
                  return (
                    <tr key={promotion.id} className="border-b border-slate-100 even:bg-amber-50/30 hover:bg-sky-50/50">
                      <td className="px-3 py-2 font-mono text-slate-600">{promotion.code}</td>
                      <td className="px-3 py-2 font-semibold text-slate-800">{promotion.name}</td>
                      <td className="px-3 py-2 text-slate-700">{rewards.length ? rewards.join(", ") : "Chiết khấu / tặng cùng sản phẩm"}</td>
                      <td className="px-3 py-2">{targetLabel(promotion)}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-slate-600">{formatDate(promotion.start_date)} – {formatDate(promotion.end_date)}</td>
                      <td className="px-3 py-2">
                        <span className={`rounded px-2 py-0.5 text-[10px] font-semibold ${promotion.is_locked ? "bg-amber-100 text-amber-800" : promotion.is_active ? "bg-emerald-100 text-emerald-700" : "bg-slate-100 text-slate-500"}`}>
                          {promotion.is_locked ? "Đang khóa" : promotion.is_active ? "Đang bật" : "Tạm dừng"}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {formOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-3 sm:p-6">
          <div role="dialog" aria-modal="true" aria-labelledby="promotion-form-title" className="flex max-h-[95vh] w-full max-w-5xl flex-col overflow-hidden border border-slate-400 bg-white shadow-lg">
            <header className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <Gift size={17} className="text-red-500" />
                <h2 id="promotion-form-title" className="text-xs font-bold uppercase tracking-wide text-white">Tạo chương trình khuyến mãi</h2>
              </div>
              <button type="button" onClick={() => setFormOpen(false)} className="rounded p-1 text-white hover:bg-white/10" aria-label="Đóng"><X size={16} /></button>
            </header>
            <div className="overflow-y-auto">
              <section className="border-b border-slate-200 px-3 py-2.5">
                <h3 className="mb-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">Thông tin chương trình</h3>
                <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
                  <label className="sm:col-span-2">
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Tên CTKM *</span>
                    <input autoFocus value={form.name} onChange={(event) => updateForm({ name: event.target.value })} maxLength={160} className={inputCls} placeholder="Ví dụ: Mua 10 thùng tặng 1 thùng" />
                  </label>
                  <label>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Từ ngày *</span>
                    <input type="date" value={form.startDate} onChange={(event) => updateForm({ startDate: event.target.value })} className={inputCls} />
                  </label>
                  <label>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Đến ngày *</span>
                    <input type="date" value={form.endDate} onChange={(event) => updateForm({ endDate: event.target.value })} className={inputCls} />
                  </label>
                  <label className="sm:col-span-2 xl:col-span-4">
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Ghi chú</span>
                    <input value={form.description} onChange={(event) => updateForm({ description: event.target.value })} maxLength={255} className={inputCls} />
                  </label>
                </div>
              </section>

              <section className="border-b border-slate-200 px-3 py-2.5">
                <h3 className="mb-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">Đối tượng và sản phẩm áp dụng</h3>
                <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
                  <label>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Đối tượng khách hàng</span>
                    <select value={form.targetScope} onChange={(event) => updateForm({ targetScope: event.target.value as PromotionForm["targetScope"] })} className={inputCls}>
                      <option value="ALL">Tất cả khách hàng</option>
                      <option value="CUSTOMER_TYPE">Theo loại khách hàng</option>
                      <option value="STORES">Theo cửa hàng</option>
                    </select>
                  </label>
                  {form.targetScope === "CUSTOMER_TYPE" && (
                    <label>
                      <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Loại khách hàng</span>
                      <select value={form.customerType} onChange={(event) => updateForm({ customerType: event.target.value as PromotionForm["customerType"] })} className={inputCls}>
                        <option value="DISTRIBUTOR">Nhà phân phối</option>
                        <option value="WHOLESALE">Bán sỉ</option>
                        <option value="HORECA">HORECA</option>
                        <option value="RETAIL">Bán lẻ</option>
                      </select>
                    </label>
                  )}
                  <label>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Phạm vi sản phẩm</span>
                    <select value={form.productScope} onChange={(event) => updateForm({ productScope: event.target.value as PromotionForm["productScope"] })} className={inputCls}>
                      <option value="SELECTED">Sản phẩm được chọn</option>
                      <option value="SUPPLIER">Theo nhà cung cấp</option>
                    </select>
                  </label>
                  {form.productScope === "SUPPLIER" && (
                    <label>
                      <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Nhà cung cấp</span>
                      <select value={form.supplier} onChange={(event) => updateForm({ supplier: event.target.value })} className={inputCls}>
                        <option value="">-- Chọn nhà cung cấp --</option>
                        {suppliers.map((supplier) => <option key={supplier} value={supplier}>{supplier}</option>)}
                      </select>
                    </label>
                  )}
                </div>
                {form.targetScope === "STORES" && (
                  <div className="mt-2">
                    <label className="relative block">
                      <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                      <input value={storeSearch} onChange={(event) => setStoreSearch(event.target.value)} className={`${inputCls} pl-7`} placeholder="Tìm mã hoặc tên cửa hàng..." />
                    </label>
                    <div className="mt-1 grid max-h-28 grid-cols-1 gap-x-3 gap-y-1 overflow-y-auto rounded border border-slate-200 p-2 sm:grid-cols-2">
                      {matchingStores.map((store) => (
                        <label key={store.id} className="flex items-center gap-2 text-[10px] text-slate-700">
                          <input type="checkbox" checked={form.selectedStoreIds.includes(store.id)} onChange={() => toggleStore(store.id)} />
                          <span>{store.code} · {store.name}</span>
                        </label>
                      ))}
                      {matchingStores.length === 0 && <span className="text-[10px] text-slate-400">Không tìm thấy cửa hàng.</span>}
                    </div>
                  </div>
                )}
                {form.productScope === "SELECTED" && (
                  <div className="mt-2">
                    <label className="relative block">
                      <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                      <input value={productSearch} onChange={(event) => setProductSearch(event.target.value)} className={`${inputCls} pl-7`} placeholder="Tìm mã hoặc tên sản phẩm áp dụng..." />
                    </label>
                    <div className="mt-1 grid max-h-36 grid-cols-1 gap-x-3 gap-y-1 overflow-y-auto rounded border border-slate-200 p-2 sm:grid-cols-2">
                      {matchingProducts.map((product) => (
                        <label key={product.id} className="flex items-center gap-2 text-[10px] text-slate-700">
                          <input type="checkbox" checked={form.selectedProductIds.includes(product.id)} onChange={() => toggleProduct(product.id)} />
                          <span>{product.distributor_sku} · {product.distributor_product_name}</span>
                        </label>
                      ))}
                      {matchingProducts.length === 0 && <span className="text-[10px] text-slate-400">Không tìm thấy sản phẩm.</span>}
                    </div>
                    <p className="mt-1 text-[10px] text-slate-500">Đã chọn {formatNumber(form.selectedProductIds.length)} sản phẩm áp dụng.</p>
                  </div>
                )}
              </section>

              <section className="px-3 py-2.5">
                <h3 className="mb-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">Điều kiện và quyền lợi</h3>
                <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
                  <label>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Điều kiện theo</span>
                    <select value={form.rule.triggerType} onChange={(event) => updateForm({ rule: { ...form.rule, triggerType: event.target.value as RuleForm["triggerType"] } })} className={inputCls}>
                      <option value="QUANTITY">Số lượng</option>
                      <option value="AMOUNT">Giá trị đơn hàng</option>
                    </select>
                  </label>
                  {form.rule.triggerType === "QUANTITY" ? (
                    <>
                      <label>
                        <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Số lượng tối thiểu</span>
                        <input type="number" min="1" value={form.rule.minQuantity} onChange={(event) => updateForm({ rule: { ...form.rule, minQuantity: event.target.value } })} className={inputCls} />
                      </label>
                      <label>
                        <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">ĐVT điều kiện</span>
                        <select value={form.rule.quantityUnit} onChange={(event) => updateForm({ rule: { ...form.rule, quantityUnit: event.target.value as RuleForm["quantityUnit"] } })} className={inputCls}>
                          <option value="CARTON">Thùng</option>
                          <option value="BOX">Hộp / đơn vị lẻ</option>
                        </select>
                      </label>
                      <label>
                        <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Số lượng tối đa (không bắt buộc)</span>
                        <input type="number" min="1" value={form.rule.maxQuantity} onChange={(event) => updateForm({ rule: { ...form.rule, maxQuantity: event.target.value } })} className={inputCls} />
                      </label>
                    </>
                  ) : (
                    <>
                      <label>
                        <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Giá trị tối thiểu (đ)</span>
                        <input type="number" min="1" value={form.rule.minAmount} onChange={(event) => updateForm({ rule: { ...form.rule, minAmount: event.target.value } })} className={inputCls} />
                      </label>
                      <label>
                        <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Giá trị tối đa (không bắt buộc)</span>
                        <input type="number" min="1" value={form.rule.maxAmount} onChange={(event) => updateForm({ rule: { ...form.rule, maxAmount: event.target.value } })} className={inputCls} />
                      </label>
                    </>
                  )}
                  <label>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">Loại quyền lợi</span>
                    <select value={form.rule.rewardType} onChange={(event) => updateForm({ rule: { ...form.rule, rewardType: event.target.value as RuleForm["rewardType"] } })} className={inputCls}>
                      <option value="FREE_QUANTITY">Tặng sản phẩm</option>
                      <option value="DISCOUNT_AMOUNT">Chiết khấu số tiền</option>
                      <option value="DISCOUNT_PERCENT">Chiết khấu phần trăm</option>
                    </select>
                  </label>
                  <label>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      {form.rule.rewardType === "FREE_QUANTITY" ? "SL tặng mặc định" : form.rule.rewardType === "DISCOUNT_PERCENT" ? "Tỷ lệ chiết khấu (%)" : "Số tiền chiết khấu (đ)"}
                    </span>
                    <input type="number" min="0" step={form.rule.rewardType === "FREE_QUANTITY" ? "1" : "any"} max={form.rule.rewardType === "DISCOUNT_PERCENT" ? "100" : undefined} value={form.rule.rewardValue} onChange={(event) => updateForm({ rule: { ...form.rule, rewardValue: event.target.value } })} className={inputCls} />
                  </label>
                  {form.rule.rewardType === "FREE_QUANTITY" && (
                    <label>
                      <span className="mb-0.5 block text-[10px] font-semibold text-slate-600">ĐVT tặng mặc định</span>
                      <select value={form.rule.rewardUnit} onChange={(event) => updateForm({ rule: { ...form.rule, rewardUnit: event.target.value as RuleForm["rewardUnit"] } })} className={inputCls}>
                        <option value="BOX">Hộp / đơn vị lẻ</option>
                        <option value="CARTON">Thùng</option>
                      </select>
                    </label>
                  )}
                </div>
                {form.rule.rewardType === "FREE_QUANTITY" && (
                  <div className="mt-3 rounded border border-slate-200 bg-slate-50 p-2">
                    <div className="mb-2 flex items-center justify-between gap-2">
                      <div>
                        <p className="text-[10px] font-semibold text-slate-700">Sản phẩm khuyến mại</p>
                        <p className="text-[10px] text-slate-500">Chọn tên sản phẩm và đơn vị riêng cho từng quà tặng; để trống sẽ tặng cùng sản phẩm áp dụng.</p>
                      </div>
                      <button type="button" onClick={addRewardDetail} className="inline-flex shrink-0 items-center gap-1 rounded border border-sky-200 bg-white px-2 py-1 text-[10px] font-semibold text-sky-700 hover:bg-sky-50">
                        <Plus size={12} /> Thêm sản phẩm KM
                      </button>
                    </div>
                    {rewardDetails.length > 0 && (
                      <>
                        <label className="relative mb-2 block">
                          <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                          <input value={rewardSearch} onChange={(event) => setRewardSearch(event.target.value)} className={`${inputCls} pl-7`} placeholder="Tìm sản phẩm khuyến mại..." />
                        </label>
                        <div className="space-y-1.5">
                          {rewardDetails.map((item, index) => (
                            <div key={index} className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_7rem_9rem_2rem]">
                              <select value={item.product_id} onChange={(event) => updateRewardDetail(index, { product_id: event.target.value })} className={inputCls}>
                                <option value="">-- Chọn tên sản phẩm KM --</option>
                                {matchingRewardProducts.map((product) => (
                                  <option key={product.id} value={product.id} disabled={rewardDetails.some((other, otherIndex) => otherIndex !== index && Number(other.product_id) === product.id)}>
                                    {product.distributor_sku} · {product.distributor_product_name}
                                  </option>
                                ))}
                              </select>
                              <input aria-label="Số lượng sản phẩm khuyến mại" type="number" min="1" value={item.quantity} onChange={(event) => updateRewardDetail(index, { quantity: event.target.value })} className={inputCls} />
                              <select aria-label="Đơn vị sản phẩm khuyến mại" value={item.unit} onChange={(event) => updateRewardDetail(index, { unit: event.target.value as RewardDetail["unit"] })} className={inputCls}>
                                <option value="BOX">Hộp / đơn vị lẻ</option>
                                <option value="CARTON">Thùng</option>
                              </select>
                              <button type="button" onClick={() => setRewardDetails((previous) => previous.filter((_, itemIndex) => itemIndex !== index))} aria-label="Xóa sản phẩm khuyến mại" className="rounded border border-red-200 text-red-600 hover:bg-red-50"><X size={14} className="mx-auto" /></button>
                            </div>
                          ))}
                        </div>
                        <div className="mt-2 space-y-0.5">
                          {rewardDetails.filter((item) => item.product_id).map((item) => {
                            const product = productById.get(Number(item.product_id));
                            return product ? (
                              <p key={item.product_id} className="text-[10px] text-slate-600">
                                {product.distributor_product_name} · {item.quantity} {item.unit === "CARTON" ? "thùng" : product.unit || "đơn vị"}
                              </p>
                            ) : null;
                          })}
                        </div>
                      </>
                    )}
                  </div>
                )}
              </section>
            </div>
            {formError && <p role="alert" className="border-t border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">{formError}</p>}
            <footer className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <p className="text-[10px] text-slate-500">Mã CTKM sẽ được hệ thống tạo tự động khi lưu.</p>
              <div className="flex gap-2">
                <button type="button" onClick={() => setFormOpen(false)} className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800">Hủy</button>
                <button type="button" onClick={() => void savePromotion()} disabled={saving} className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300">
                  {saving ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />} Lưu CTKM
                </button>
              </div>
            </footer>
          </div>
        </div>
      )}
    </div>
  );
}
