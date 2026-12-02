import "./globals.css";
import { THEME_SCRIPT } from "../lib/themeScript";

export const metadata = {
  title: "OpsSteward",
  description: "A maintainer agent for GitHub repositories that asks before anything public happens.",
};

export const viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#FEEFF7" },
    { media: "(prefers-color-scheme: dark)", color: "#0f0d0b" },
  ],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        {/* MANDATORY (dark mode skill): declare supported schemes to prevent FOUC. */}
        <meta name="color-scheme" content="light dark" />
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body className="min-h-[100dvh]">{children}</body>
    </html>
  );
}
