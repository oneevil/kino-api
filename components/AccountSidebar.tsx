"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { Gauge, Key, ShieldCheck, SignOut, Sliders } from "@phosphor-icons/react";
import type { UserInfo } from "@/components/AccountPanel";

/** The admin panel's sections: shown under «Панель управления» while one of them is open. */
export const PANEL_NAV = [
  { href: "/admin", label: "Обзор" },
  { href: "/admin/workers", label: "Воркеры" },
  { href: "/admin/providers", label: "Провайдеры и ключи" },
  { href: "/admin/trackers", label: "Трекеры" },
  { href: "/admin/releases", label: "Новые раздачи" },
  { href: "/admin/sync", label: "Синхронизация" },
  { href: "/admin/settings", label: "Все настройки" },
  { href: "/admin/journal", label: "Журнал изменений" },
  { href: "/admin/ips", label: "IP-лимиты" },
];

export type AccountTab = "key" | "admin";

/**
 * The account page's sidebar, shared with the admin panel: on /account the tabs switch in place (onTab), on /admin/*
 * they lead back to /account and the panel's sections open below its own item.
 */
export function AccountSidebar({
  user,
  active,
  onTab,
}: {
  user: UserInfo;
  active: AccountTab | string;
  onTab?: (tab: AccountTab) => void;
}) {
  const router = useRouter();
  const displayName =
    [user.telegram_first_name, user.telegram_last_name].filter(Boolean).join(" ") || user.username;
  const telegramLabel = user.telegram_username ? `@${user.telegram_username}` : `Telegram ID ${user.telegram_id}`;
  const inPanel = active.startsWith("/admin");

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" });
    router.push("/");
    router.refresh();
  }

  function tabItem(tab: AccountTab, icon: React.ReactNode, label: string) {
    const className = active === tab ? "active" : "";
    if (onTab)
      return (
        <button className={className} onClick={() => onTab(tab)}>
          {icon} {label}
        </button>
      );
    return (
      <Link className={className} href={tab === "key" ? "/account" : `/account?tab=${tab}`}>
        {icon} {label}
      </Link>
    );
  }

  return (
    <aside className={inPanel ? "account-sidebar in-panel" : "account-sidebar"}>
      <div className="account-avatar">{displayName.slice(0, 2).toUpperCase()}</div>
      <strong>{displayName}</strong>
      <span>{telegramLabel}</span>
      {user.is_admin && (
        <span className="admin-badge">
          <ShieldCheck size={12} weight="fill" /> Администратор
        </span>
      )}
      <nav>
        {tabItem("key", <Key size={17} />, "API-ключ")}
        {user.is_admin && tabItem("admin", <Sliders size={17} />, "Управление ключами")}
        {user.is_admin && (
          <Link className={inPanel ? "open" : ""} href="/admin">
            <Gauge size={17} /> Панель управления
          </Link>
        )}
        {inPanel &&
          PANEL_NAV.map((item) => (
            <Link key={item.href} className={item.href === active ? "sub active" : "sub"} href={item.href}>
              {item.label}
            </Link>
          ))}
      </nav>
      <button onClick={logout}>
        <SignOut size={17} /> Выйти
      </button>
    </aside>
  );
}
