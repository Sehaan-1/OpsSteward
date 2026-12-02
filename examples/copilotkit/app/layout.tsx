import type { ReactNode } from "react";

export const metadata = {
  title: "OpsSteward — CopilotKit × AG-UI Example",
  description: "Drive OpsSteward's human-in-the-loop agent from CopilotKit via AG-UI.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body style={{ margin: 0 }}>{children}</body>
    </html>
  );
}
