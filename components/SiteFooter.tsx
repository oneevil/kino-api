import Link from "next/link";
import { Database } from "@phosphor-icons/react/dist/ssr";

export function SiteFooter() {
  return (
    <footer className="site-footer">
      <div className="footer-main">
        <div>
          <Link className="site-logo" href="/">
            <span><Database size={17} weight="fill" /></span>Kino API
          </Link>
          <p>Данные о кино для приложений, ботов и сервисов.</p>
          <p>
            <a href="https://github.com/oneevil/kino-api">Исходный код</a>
            {" · "}
            <a href="https://github.com/oneevil/kino-api/blob/main/LICENSE">AGPL-3.0-only</a>
          </p>
        </div>
        <div className="footer-links">
          <div><strong>Продукт</strong><Link href="/docs">Документация</Link><Link href="/status">Статус API</Link></div>
          <div><strong>Аккаунт</strong><Link href="/auth/register">Регистрация</Link><Link href="/auth/login">Войти</Link><Link href="/account">Кабинет</Link></div>
          <div><strong>Правовая информация</strong><Link href="/privacy">Конфиденциальность</Link><Link href="/terms">Условия использования</Link></div>
        </div>
      </div>
      <div className="footer-bottom">
        <span>© {new Date().getFullYear()} Kino API</span>
        <span>OpenAPI 3.1 · JSON API</span>
      </div>
      <p className="footer-attribution">
        This product uses the <a href="https://www.themoviedb.org/">TMDB</a> API but is not endorsed or certified by TMDB.
      </p>
    </footer>
  );
}
