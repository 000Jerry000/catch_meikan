// Same columns, in the same order, as CSV_FIELDS in ../scraper.py
export const COLUMNS = [
  "id", "profile_url", "name", "role", "area", "industries", "purposes", "company_website",
  "email", "phone", "line", "chatwork", "x", "facebook", "instagram", "youtube", "tiktok",
  "contact_status", "contacts_text", "scraped_at",
];

export function toCsv(rows) {
  const cell = (v) => {
    const s = String(v ?? "");
    return /[",\r\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
  };
  const lines = [COLUMNS, ...rows.map((r) => COLUMNS.map((c) => r[c]))];
  return "﻿" + lines.map((l) => l.map(cell).join(",")).join("\r\n") + "\r\n"; // BOM for Excel
}
