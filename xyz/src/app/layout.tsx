import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "XYZ",
  description: "An example app that signs people in with Snip.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
