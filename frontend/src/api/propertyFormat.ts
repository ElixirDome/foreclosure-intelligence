import api from "./client";
import type { Property } from "./types";

export function formatAuctionDate(value?: string | null): string {
  if (!value) return "Not specified";
  const hasTime = value.includes("T");
  const hasOffset = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
  const date = new Date(hasTime && !hasOffset ? `${value}Z` : value);
  if (Number.isNaN(date.getTime())) return "Not specified";
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    timeStyle: hasTime ? "short" : undefined,
    timeZone: hasOffset ? "Asia/Kolkata" : "UTC",
  }).format(date);
}

export function propertyPhotoAttachments(property: Property) {
  return (property.sources ?? []).filter(
    (source) => source.document_type === "photographs" && /^https?:\/\//i.test(source.source_url ?? ""),
  );
}

export function propertyPhotoPreview(documentId?: number | null): string | undefined {
  return documentId ? `${(api.defaults.baseURL ?? "/api").replace(/\/+$/, "")}/documents/${documentId}/photo-preview` : undefined;
}


export function sourceDocumentUrl(url?: string | null): string | undefined {
  return url?.startsWith("/documents/") ? `${(api.defaults.baseURL ?? "/api").replace(/\/+$/, "")}${url}` : url ?? undefined;
}

export function propertyTitle(property: Property): string {
  const address = property.address.replace(/\s+/g, " ").trim();
  const opening = address.replace(/^all (?:that|the)\s+(?:the\s+)?/i, "");
  const subject = opening.split(/\s+(?:measuring|admeasuring|butted and bounded)\b/i)[0];
  const title = subject.length > 75 ? subject.split(",")[0] : subject;
  if (title && title.length <= 75) return title[0].toUpperCase() + title.slice(1);
  const kind = property.property_type?.replace(/[_-]+/g, " ").trim();
  return kind ? `${kind[0].toUpperCase()}${kind.slice(1)} property` : "Auction property";
}

export function propertyLocality(property: Property): string {
  const parts = [property.locality, property.city || property.district].filter(
    (part): part is string => Boolean(part?.trim()),
  ).map((part) => part.trim());
  return parts.filter((part, index) => parts.findIndex((value) => value.toLowerCase() === part.toLowerCase()) === index).join(", ");
}

export function formatINR(value?: number | null): string {
  return value == null ? "Not recorded" : `₹${value.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}


export function formatPercent(value?: number | null): string | undefined {
  if (value == null) return undefined;
  return `${value.toLocaleString("en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 2 })}%`;
}
