import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "eCourts Case Desk",
  description: "Local eCourts case search and automation dashboard",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
