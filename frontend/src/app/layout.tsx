import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";

const inter = Inter({ subsets: ["latin"] });

export const metadata: Metadata = {
  title: "Supply Chain Control Tower | MCP Multi-Agent Orchestrator",
  description:
    "CPU-optimized MCP-Powered Multi-Agent Supply Chain & Inventory Orchestrator",
};

const PREHYDRATION_THEME_SCRIPT = `
(function () {
  try {
    var raw = window.localStorage.getItem("supply-chain-eye-theme-v1");
    if (!raw) return;
    var parsed = JSON.parse(raw);
    var root = document.documentElement;
    if (parsed.theme === "daylight" || parsed.theme === "sepia" || parsed.theme === "sage" || parsed.theme === "night") {
      root.dataset.theme = parsed.theme;
    }
    if (parsed.warmFilter === 0 || parsed.warmFilter === 1 || parsed.warmFilter === 2) {
      root.dataset.warmth = String(parsed.warmFilter);
    }
    if (parsed.textScale === "compact" || parsed.textScale === "default" || parsed.textScale === "large") {
      root.dataset.textScale = parsed.textScale;
    }
  } catch (e) {}
})();
`;

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" data-theme="daylight" data-warmth="0" data-text-scale="default" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: PREHYDRATION_THEME_SCRIPT }} />
      </head>
      <body className={`${inter.className} min-h-screen bg-[var(--background)] text-[var(--foreground)] antialiased`}>
        {children}
        <div aria-hidden="true" className="eye-warmth-shield" />
      </body>
    </html>
  );
}
