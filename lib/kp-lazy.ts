// On-demand Kinopoisk person fetches from the API: their own daily share of the Kinopoisk budget
// (KP_LAZY_DAILY_LIMIT, counted in provider_usage as "kp-lazy") and a per-address daily cap
// (KP_LAZY_PER_IP_DAILY_LIMIT, counted per replica in memory), so one key cannot burn the workers' day.

export function kpLazyDailyLimit(): number {
  const n = Number(process.env.KP_LAZY_DAILY_LIMIT);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 3000;
}

// per address and UTC day: how many on-demand Kinopoisk person fetches it made (this replica's count)
const kpLazyByIp = new Map<string, number>();
let kpLazyDay = "";
const KP_LAZY_IP_TRACKED = 10_000;

export function kpLazyAllowedForIp(ip: string, now = new Date()): boolean {
  const day = now.toISOString().slice(0, 10);
  if (day !== kpLazyDay) {
    kpLazyByIp.clear();
    kpLazyDay = day;
  }
  const n = Number(process.env.KP_LAZY_PER_IP_DAILY_LIMIT);
  const limit = Number.isFinite(n) && n > 0 ? Math.floor(n) : 300;
  const used = kpLazyByIp.get(ip) ?? 0;
  if (used >= limit) return false;
  if (!kpLazyByIp.has(ip) && kpLazyByIp.size >= KP_LAZY_IP_TRACKED) return false; // a flood of addresses: no more today
  kpLazyByIp.set(ip, used + 1);
  return true;
}

export function resetKpLazyForTests() {
  kpLazyByIp.clear();
  kpLazyDay = "";
}
