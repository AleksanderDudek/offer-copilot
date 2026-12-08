import type { Metadata } from "next";
import Link from "next/link";
import "@fontsource-variable/fraunces/opsz.css";
import "@fontsource-variable/fraunces/opsz-italic.css";
import "@fontsource/atkinson-hyperlegible/400.css";
import "@fontsource/atkinson-hyperlegible/700.css";
import "@fontsource-variable/jetbrains-mono/index.css";
import "./globals.css";
import { HealthDot } from "@/components/HealthDot";
import { KeyDialog } from "@/components/KeyDialog";
import { Nav } from "@/components/Nav";

export const metadata: Metadata = {
  title: "Offer Copilot",
  description: "Job offer analysis, a tailored CV and message, with you deciding at every step.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <a className="skip-link" href="#main">
          Skip to content
        </a>
        <header className="masthead">
          <div className="masthead-inner">
            <Link href="/" className="brand">
              <span className="brand-name">Offer Copilot</span>
              <span className="brand-tag">your application dossier</span>
            </Link>
            <Nav />
            <div className="masthead-tools">
              <HealthDot />
              <KeyDialog />
            </div>
          </div>
        </header>
        <main id="main" tabIndex={-1}>
          {children}
        </main>
      </body>
    </html>
  );
}
