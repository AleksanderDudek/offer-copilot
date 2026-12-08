"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  ["/", "New run"],
  ["/history/", "History"],
  ["/tracker/", "Tracker"],
  ["/me/", "Profile"],
  ["/dashboard/", "Dashboard"],
] as const;

export function Nav() {
  const path = usePathname();
  // the page itself is "page"; a run belongs to the History section ("true": current section, not this page)
  const current = (href: string): "page" | "true" | undefined => {
    if (href === "/" ? path === "/" : path.startsWith(href)) return "page";
    return href === "/history/" && path.startsWith("/run") ? "true" : undefined;
  };
  return (
    <nav className="nav" aria-label="Main">
      {LINKS.map(([href, label]) => (
        <Link key={href} href={href} aria-current={current(href)}>
          {label}
        </Link>
      ))}
    </nav>
  );
}
