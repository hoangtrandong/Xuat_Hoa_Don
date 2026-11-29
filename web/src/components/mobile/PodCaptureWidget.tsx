"use client";

import { useRef, useState } from "react";
import { Camera, CheckCircle2, Eraser, Loader2, MapPin, PenTool, Trash2 } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";

export interface PodCaptureResult {
  podImageUrl: string;
  podSignatureUrl?: string;
  gpsLat?: number;
  gpsLng?: number;
}

interface PodCaptureWidgetProps {
  orderNumber: string;
  value: PodCaptureResult;
  onChange: (next: PodCaptureResult) => void;
}

async function compressImageWithWatermark(
  file: File,
  orderNumber: string,
  gps?: { lat: number; lng: number } | null
): Promise<Blob> {
  const bitmap = await createImageBitmap(file);
  const maxDim = 1280;
  const scale = Math.min(1, maxDim / Math.max(bitmap.width, bitmap.height));
  const w = Math.max(1, Math.round(bitmap.width * scale));
  const h = Math.max(1, Math.round(bitmap.height * scale));

  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Không khởi tạo được canvas nén ảnh.");

  ctx.drawImage(bitmap, 0, 0, w, h);

  // Watermark bottom bar with timestamp, order number, and GPS
  const nowStr = new Date().toLocaleString("vi-VN");
  const gpsStr = gps ? `GPS: ${gps.lat.toFixed(5)}, ${gps.lng.toFixed(5)}` : "GPS: --";
  const label = `POD ${orderNumber} · ${nowStr} · ${gpsStr}`;

  const barH = Math.max(28, Math.round(h * 0.05));
  ctx.fillStyle = "rgba(20, 38, 61, 0.78)";
  ctx.fillRect(0, h - barH, w, barH);
  ctx.fillStyle = "#ffffff";
  ctx.font = `bold ${Math.max(12, Math.round(barH * 0.48))}px sans-serif`;
  ctx.textBaseline = "middle";
  ctx.fillText(label, 10, h - barH / 2);

  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => {
        if (!blob) reject(new Error("Không thể nén ảnh POD."));
        else resolve(blob);
      },
      "image/jpeg",
      0.74
    );
  });
}

async function uploadBlobToPod(blob: Blob, filename: string): Promise<string> {
  const form = new FormData();
  form.append("file", blob, filename);
  const res = await apiFetch(`${API_URL}/uploads/pod`, {
    method: "POST",
    body: form,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.url) {
    throw new Error(data.detail ?? "Tải ảnh POD thất bại.");
  }
  return String(data.url);
}

export default function PodCaptureWidget({
  orderNumber,
  value,
  onChange,
}: PodCaptureWidgetProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const isDrawingRef = useRef(false);

  const [uploadingPhoto, setUploadingPhoto] = useState(false);
  const [uploadingSig, setUploadingSig] = useState(false);
  const [hasDrawnSig, setHasDrawnSig] = useState(false);
  const [localPreview, setLocalPreview] = useState<string>("");
  const [gpsStatus, setGpsStatus] = useState<string>("");
  const [error, setError] = useState("");

  function requestGps(): Promise<{ lat: number; lng: number } | null> {
    return new Promise((resolve) => {
      if (typeof navigator === "undefined" || !navigator.geolocation) {
        resolve(null);
        return;
      }
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          const coords = { lat: pos.coords.latitude, lng: pos.coords.longitude };
          setGpsStatus(`${coords.lat.toFixed(5)}, ${coords.lng.toFixed(5)}`);
          resolve(coords);
        },
        () => resolve(null),
        { enableHighAccuracy: true, timeout: 4000 }
      );
    });
  }

  async function handlePhotoSelected(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setError("");
    setUploadingPhoto(true);
    try {
      const gps = await requestGps();
      const compressed = await compressImageWithWatermark(file, orderNumber, gps);
      const previewUrl = URL.createObjectURL(compressed);
      setLocalPreview(previewUrl);
      const uploadedUrl = await uploadBlobToPod(compressed, `pod_${orderNumber}.jpg`);
      onChange({
        ...value,
        podImageUrl: uploadedUrl,
        gpsLat: gps?.lat ?? value.gpsLat,
        gpsLng: gps?.lng ?? value.gpsLng,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi chụp/tải ảnh POD.");
    } finally {
      setUploadingPhoto(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  }

  function getPoint(e: React.PointerEvent<HTMLCanvasElement>) {
    const canvas = canvasRef.current;
    if (!canvas) return { x: 0, y: 0 };
    const rect = canvas.getBoundingClientRect();
    return {
      x: ((e.clientX - rect.left) / rect.width) * canvas.width,
      y: ((e.clientY - rect.top) / rect.height) * canvas.height,
    };
  }

  function startDraw(e: React.PointerEvent<HTMLCanvasElement>) {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    canvas.setPointerCapture(e.pointerId);
    isDrawingRef.current = true;
    const pt = getPoint(e);
    ctx.beginPath();
    ctx.moveTo(pt.x, pt.y);
    ctx.lineWidth = 2.4;
    ctx.lineCap = "round";
    ctx.strokeStyle = "#0f172a";
  }

  function moveDraw(e: React.PointerEvent<HTMLCanvasElement>) {
    if (!isDrawingRef.current) return;
    const ctx = canvasRef.current?.getContext("2d");
    if (!ctx) return;
    const pt = getPoint(e);
    ctx.lineTo(pt.x, pt.y);
    ctx.stroke();
    setHasDrawnSig(true);
  }

  function endDraw() {
    isDrawingRef.current = false;
  }

  function clearSignature() {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (canvas && ctx) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    }
    setHasDrawnSig(false);
    onChange({ ...value, podSignatureUrl: undefined });
  }

  async function saveSignature() {
    const canvas = canvasRef.current;
    if (!canvas || !hasDrawnSig) return;
    setError("");
    setUploadingSig(true);
    try {
      const blob = await new Promise<Blob>((resolve, reject) => {
        canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("Không xuất được chữ ký."))), "image/png");
      });
      const url = await uploadBlobToPod(blob, `sig_${orderNumber}.png`);
      onChange({ ...value, podSignatureUrl: url });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi lưu chữ ký.");
    } finally {
      setUploadingSig(false);
    }
  }

  return (
    <div className="space-y-2.5">
      {error && (
        <div className="rounded border border-red-200 bg-red-50 px-2 py-1 text-[11px] text-red-700">
          {error}
        </div>
      )}

      {/* 1. Chụp ảnh biên bản giao nhận */}
      <div>
        <label className="mb-1 block text-[10px] font-semibold text-slate-600">
          1. Ảnh biên bản / Hàng đã giao (POD) <span className="text-red-500">*</span>
        </label>
        <input
          ref={fileInputRef}
          type="file"
          accept="image/*"
          capture="environment"
          onChange={handlePhotoSelected}
          className="hidden"
        />
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={uploadingPhoto}
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex flex-1 items-center justify-center gap-1.5 rounded border border-sky-300 bg-sky-50 px-3 py-2 text-xs font-semibold text-sky-800 active:bg-sky-100 disabled:opacity-60"
          >
            {uploadingPhoto ? <Loader2 size={14} className="animate-spin" /> : <Camera size={14} />}
            {uploadingPhoto ? "Đang nén & tải ảnh..." : value.podImageUrl ? "Chụp lại ảnh POD" : "Chụp ảnh biên bản (Camera)"}
          </button>
          {value.podImageUrl && (
            <button
              type="button"
              onClick={() => {
                setLocalPreview("");
                onChange({ ...value, podImageUrl: "" });
              }}
              className="rounded border border-rose-200 bg-rose-50 p-2 text-rose-600"
              title="Xóa ảnh"
            >
              <Trash2 size={14} />
            </button>
          )}
        </div>
        {(localPreview || value.podImageUrl) && (
          <div className="mt-1.5 rounded border border-emerald-200 bg-emerald-50/40 p-1.5">
            {localPreview && (
              <img src={localPreview} alt="POD preview" className="max-h-36 w-full rounded object-contain bg-slate-900/5" />
            )}
            <div className="mt-1 flex items-center justify-between text-[10px] text-emerald-700">
              <span className="inline-flex items-center gap-1 font-semibold">
                <CheckCircle2 size={11} /> Đã tải ảnh POD lên hệ thống
              </span>
              {gpsStatus && (
                <span className="inline-flex items-center gap-0.5 text-slate-500">
                  <MapPin size={10} /> {gpsStatus}
                </span>
              )}
            </div>
          </div>
        )}
      </div>

      {/* 2. Chữ ký khách hàng cảm ứng (tùy chọn) */}
      <div>
        <div className="mb-1 flex items-center justify-between">
          <label className="text-[10px] font-semibold text-slate-600 inline-flex items-center gap-1">
            <PenTool size={11} /> 2. Chữ ký chủ cửa hàng (tùy chọn)
          </label>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={clearSignature}
              className="inline-flex items-center gap-0.5 text-[10px] text-slate-500 hover:text-rose-600"
            >
              <Eraser size={11} /> Xóa
            </button>
            {hasDrawnSig && !value.podSignatureUrl && (
              <button
                type="button"
                disabled={uploadingSig}
                onClick={saveSignature}
                className="rounded bg-sky-600 px-2 py-0.5 text-[10px] font-semibold text-white disabled:bg-slate-300"
              >
                {uploadingSig ? "Đang lưu..." : "Lưu chữ ký"}
              </button>
            )}
          </div>
        </div>
        <canvas
          ref={canvasRef}
          width={360}
          height={110}
          onPointerDown={startDraw}
          onPointerMove={moveDraw}
          onPointerUp={endDraw}
          onPointerCancel={endDraw}
          className="w-full touch-none rounded border border-dashed border-slate-300 bg-slate-50"
        />
        {value.podSignatureUrl && (
          <p className="mt-0.5 text-[10px] font-semibold text-emerald-700">
            ✓ Đã lưu chữ ký khách hàng
          </p>
        )}
      </div>
    </div>
  );
}
