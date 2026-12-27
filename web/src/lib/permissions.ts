"use client";

import { Fragment, createElement, type ReactNode, useMemo } from "react";
import { useAuthSession } from "@/lib/auth-session";
import { menuItems } from "@/lib/menu";

export type PermissionAction = "view" | "create" | "update" | "delete";

interface RouteScreenRule {
  href: string;
  screenKey: string;
}

const ROUTE_SCREEN_RULES: RouteScreenRule[] = (() => {
  const list: RouteScreenRule[] = [];
  for (const item of menuItems) {
    if (item.children && item.children.length > 0) {
      for (const child of item.children) {
        if (child.screenKey) {
          list.push({ href: child.href, screenKey: child.screenKey });
        }
      }
    } else if (item.screenKey) {
      list.push({ href: item.href, screenKey: item.screenKey });
    }
  }
  // Ưu tiên route cụ thể (dài hơn) khớp trước
  list.sort((a, b) => b.href.length - a.href.length);
  return list;
})();

export function resolveScreenKeyForPath(pathname: string | null | undefined): string | null {
  if (!pathname) return null;
  const clean = pathname.length > 1 && pathname.endsWith("/") ? pathname.slice(0, -1) : pathname;
  if (clean === "/") return "dashboard";
  for (const rule of ROUTE_SCREEN_RULES) {
    if (rule.href === "/") continue;
    if (clean === rule.href || clean.startsWith(`${rule.href}/`)) {
      return rule.screenKey;
    }
  }
  return null;
}

export function usePermission() {
  const session = useAuthSession();
  const isAdmin =
    session.isAdmin ||
    session.isSuperAdmin ||
    session.username.trim().toLowerCase() === "admin" ||
    session.roles.some((r) => r.trim().toLowerCase() === "admin");

  const permSet = useMemo(() => new Set(session.permissions || []), [session.permissions]);

  const can = (screenKey: string, action: PermissionAction): boolean => {
    if (!screenKey) return true;
    if (isAdmin) return true;
    // Khi phiên mới mở chưa tải xong /auth/me, tạm không khóa nhầm để tránh giật UI
    if (!session.permissionsLoaded) return true;
    return permSet.has(`${screenKey}.${action}`);
  };

  const canView = (screenKey?: string): boolean => {
    if (!screenKey) return true;
    return can(screenKey, "view");
  };

  const canAccessPath = (pathname: string | null | undefined): boolean => {
    if (isAdmin || !session.permissionsLoaded) return true;
    const screenKey = resolveScreenKeyForPath(pathname);
    if (!screenKey) return true;
    return canView(screenKey);
  };

  const firstAllowedHref = useMemo(() => {
    for (const item of menuItems) {
      if (item.children && item.children.length > 0) {
        for (const child of item.children) {
          if (isAdmin || !session.permissionsLoaded || !child.screenKey || permSet.has(`${child.screenKey}.view`)) {
            return child.href;
          }
        }
      } else if (isAdmin || !session.permissionsLoaded || !item.screenKey || permSet.has(`${item.screenKey}.view`)) {
        return item.href;
      }
    }
    return "/";
  }, [isAdmin, session.permissionsLoaded, permSet]);

  return {
    isAdmin,
    permissionsLoaded: session.permissionsLoaded,
    permissions: session.permissions,
    roles: session.roles,
    can,
    canView,
    canAccessPath,
    firstAllowedHref,
  };
}

export function Can({
  screen,
  action,
  fallback = null,
  children,
}: {
  screen: string;
  action: PermissionAction;
  fallback?: ReactNode;
  children: ReactNode;
}) {
  const { can } = usePermission();
  return can(screen, action)
    ? createElement(Fragment, null, children)
    : createElement(Fragment, null, fallback);
}
