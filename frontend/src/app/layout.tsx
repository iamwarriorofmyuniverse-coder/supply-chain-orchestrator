import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";

const inter = Inter({ subsets: ["latin"] });

export const metadata: Metadata = {
  title: "Supply Chain Control Tower | MCP Multi-Agent Orchestrator",
  description:
    "CPU-optimized MCP-Powered Multi-Agent Supply Chain & Inventory Orchestrator",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className={`${inter.className} min-h-screen bg-slate-50 text-slate-950 antialiased`}>
        {children}
      </body>
    </html>
  );
}
