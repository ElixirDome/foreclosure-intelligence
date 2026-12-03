import PropertySourceLinks from "../components/PropertySourceLinks";
import { formatAuctionDate, formatINR, formatPercent, propertyPhotoAttachments, propertyPhotoPreview, propertyTitle } from "../api/propertyFormat";
import type { Property } from "../api/types";
import { useEffect, useState } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import api from "../api/client";
import { getPropertyEvidence } from "../api/rag";
import type { EvidenceItem, DocumentItem, PropertyAnalysis } from "../api/types";
import { useAnalyst } from "../context/AnalystContext";

export function getDocumentBadgeInfo(docType?: string | null, title?: string | null, filename?: string | null): {
  icon: string;
  label: string;
  color: string;
  bg: string;
  borderColor: string;
  isUpsideDown: boolean;
} {
  const t = `${docType || ""} ${title || ""} ${filename || ""}`.toLowerCase();
  const isTradexRor = t.includes("ror") && (t.includes("tradex") || t.includes("493142"));

  if (docType === "record_of_rights" || t.includes("ror") || t.includes("record of right") || t.includes("khatiyan") || t.includes("patta")) {
    return {
      icon: "📜",
      label: "Record of Rights (ROR)",
      color: "#92400e",
      bg: "#fffbeb",
      borderColor: "#fde68a",
      isUpsideDown: isTradexRor,
    };
  }
  if (docType === "photographs" || t.includes("photo") || t.includes("image") || t.includes("pic")) {
    return {
      icon: "📸",
      label: "Site Photographs",
      color: "#1e40af",
      bg: "#eff6ff",
      borderColor: "#bfdbfe",
      isUpsideDown: false,
    };
  }
  if (docType === "tender_terms" || t.includes("terms") || t.includes("condition") || t.includes("tender") || t.includes("annexure")) {
    return {
      icon: "📋",
      label: "Terms & Conditions",
      color: "#475569",
      bg: "#f1f5f9",
      borderColor: "#cbd5e1",
      isUpsideDown: false,
    };
  }
  if (docType === "possession_notice" || t.includes("possession")) {
    return {
      icon: "📌",
      label: "Possession Notice",
      color: "#b45309",
      bg: "#fffbeb",
      borderColor: "#fde68a",
      isUpsideDown: false,
    };
  }
  if (docType === "demand_notice" || t.includes("demand")) {
    return {
      icon: "⚠️",
      label: "Demand Notice (13(2))",
      color: "#991b1b",
      bg: "#fef2f2",
      borderColor: "#fecaca",
      isUpsideDown: false,
    };
  }
  if (docType === "corrigendum" || t.includes("corrigendum") || t.includes("extension")) {
    return {
      icon: "📝",
      label: "Corrigendum / Extension",
      color: "#6b21a8",
      bg: "#faf5ff",
      borderColor: "#e9d5ff",
      isUpsideDown: false,
    };
  }
  if (docType === "title_deed" || t.includes("sale deed") || t.includes("title deed") || t.includes("conveyance")) {
    return {
      icon: "📑",
      label: "Title Deed",
      color: "#0f766e",
      bg: "#f0fdfa",
      borderColor: "#99f6e4",
      isUpsideDown: false,
    };
  }
  // Default: Sale notice
  return {
    icon: "📄",
    label: "Official Sale Notice",
    color: "#047857",
    bg: "#ecfdf5",
    borderColor: "#a7f3d0",
    isUpsideDown: false,
  };
}

function deduplicateDocuments(items: DocumentItem[]): DocumentItem[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    let sourceUrl = (item.source_url || "").trim();
    try {
      const parsed = new URL(sourceUrl);
      parsed.hash = "";
      parsed.hostname = parsed.hostname.toLowerCase();
      sourceUrl = parsed.toString();
    } catch {
      sourceUrl = sourceUrl.split("#", 1)[0];
    }

    const key = [
      sourceUrl,
      item.source_name,
      item.document_type,
      item.title || "",
    ].join("\u001f");

    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function PropertyDetails() {
  const { id } = useParams();
  const { openAnalyst } = useAnalyst();

  const [property, setProperty] = useState<Property | null>(null);
  const [analysis, setAnalysis] = useState<PropertyAnalysis | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [documentsLoading, setDocumentsLoading] = useState(true);
  const [evidence, setEvidence] = useState<EvidenceItem[]>([]);
  const [showEvidence, setShowEvidence] = useState(false);

  const [favorites, setFavorites] = useState<number[]>(() => {
    try {
      const saved = localStorage.getItem("fc_favorites");
      return saved ? JSON.parse(saved) : [];
    } catch {
      return [];
    }
  });

  const isFavorited = id ? favorites.includes(Number(id)) : false;

  function toggleFavorite() {
    if (!id) return;
    const numId = Number(id);
    setFavorites((prev) => {
      const next = prev.includes(numId) ? prev.filter((item) => item !== numId) : [...prev, numId];
      localStorage.setItem("fc_favorites", JSON.stringify(next));
      return next;
    });
  }

  useEffect(() => {
    if (!id) return;
    let active = true;
    let inFlight = false;
    let statusTimer: number | undefined;
    const controller = new AbortController();

    setLoading(true);
    setError("");
    setProperty(null);
    setAnalysis(null);
    setDocuments([]);
    setDocumentsLoading(true);
    setEvidence([]);

    async function refreshLiveData(initial = false) {
      if (!active || inFlight || (!initial && document.visibilityState === "hidden")) return;
      inFlight = true;
      const config = { signal: controller.signal };
      try {
        const [record, report, files, fieldEvidence] = await Promise.allSettled([
          api.get<Property>(`/properties/${id}`, config),
          api.get<PropertyAnalysis>(`/properties/${id}/analysis`, config),
          api.get<DocumentItem[]>(`/properties/${id}/documents`, config),
          getPropertyEvidence(Number(id), controller.signal),
        ]);

        if (!active) return;
        if (record.status === "fulfilled") {
          setProperty(record.value.data);
          setError("");
          window.clearTimeout(statusTimer);
          const now = Date.now();
          const round = record.value.data.auction_round_status;
          const boundary = Math.min(...[round?.auction_start_at, round?.auction_close_at]
            .map((value) => value ? Date.parse(value) : NaN).filter((time) => time > now));
          if (Number.isFinite(boundary) && boundary - now <= 2_147_483_647) {
            statusTimer = window.setTimeout(() => void refreshLiveData(), boundary - now + 50);
          }
        } else if (initial) {
          setError("Could not load property details.");
        }
        if (report.status === "fulfilled") setAnalysis(report.value.data);
        if (files.status === "fulfilled") setDocuments(deduplicateDocuments(files.value.data));
        if (fieldEvidence.status === "fulfilled") setEvidence(fieldEvidence.value);
      } finally {
        inFlight = false;
        if (active && initial) {
          setLoading(false);
          setDocumentsLoading(false);
        }
      }
    }

    void refreshLiveData(true);
    const timer = window.setInterval(() => { void refreshLiveData(); }, 30_000);
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") void refreshLiveData();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      active = false;
      controller.abort();
      window.clearInterval(timer);
      window.clearTimeout(statusTimer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [id]);

  if (loading || (property !== null && property.id !== Number(id))) {
    return (
      <div className="page">
        <p className="loading">Loading property #{id}…</p>
      </div>
    );
  }

  if (error || !property) {
    return (
      <div className="page">
        <p className="error">{error || "Property not found."}</p>
        <Link to="/dashboard">← Back to listings</Link>
      </div>
    );
  }

  const replacement = property.extra_data?.listing_replaced_by;
  if (typeof replacement === "number") {
    return <Navigate to={`/properties/${replacement}`} replace />;
  }

  const emdPercentage = formatPercent(property.emd_percentage);
  const reserveRate = property.reserve_price_per_sqft == null
    ? property.extra_data?.bundled_assets ? "Bundled sale" : "Not specified"
    : `${formatINR(property.reserve_price_per_sqft)} / sq ft`;

  const photoAttachments = propertyPhotoAttachments(property);
  const assessmentLabel = analysis?.assessment_label || "Further investigation required";
  const areaBreakdown = analysis?.area_breakdown;
  const thirdPartyDues = analysis?.disclosed_third_party_dues || null;
  const borrowerDebt = analysis?.borrower_recovery_debt || null;

  return (
    <div className="page">
      <div className="navbar" style={{ justifyContent: "space-between" }}>
        <div style={{ display: "flex", gap: 12 }}>
          <Link to="/dashboard">← Back to Feed</Link>
          <button type="button" onClick={() => openAnalyst(property.id, property.address)}>Research AI</button>
          <Link to="/admin/import">Bank Sources</Link>
        </div>

        <button
          type="button"
          onClick={toggleFavorite}
          style={{
            background: isFavorited ? "#f43f5e" : "var(--bg-surface)",
            color: isFavorited ? "#ffffff" : "var(--text-primary)",
            border: "1px solid var(--border-subtle)",
            borderRadius: 999,
            padding: "8px 16px",
            fontSize: 13,
            fontWeight: 700,
            cursor: "pointer",
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            transition: "all 0.2s ease",
          }}
        >
          <span>{isFavorited ? "❤️ Saved to Favorites" : "🤍 Save to Favorites"}</span>
        </button>
      </div>

      <div className="bn-detail-hero">
        <div className="bn-detail-meta-bar">
          <span className="bn-bank-badge">
            🏦 LOT {property.id}
          </span>
          <div className="bn-ribbon-badges">
            <span className="bn-pill bn-pill-type">
              🏡 {property.property_type ?? "Property"}
            </span>
            {property.auction_date && (
              <span className="bn-pill bn-pill-auction-date">
                📅 Auction: {property.auction_date}
              </span>
            )}
            <span
              className="bn-pill bn-pill-possession"
              style={{
                background: property.auction_round_status?.bidding_ended ? "#fff7ed" : undefined,
                color: property.auction_round_status?.bidding_ended ? "#9a3412" : undefined,
                borderColor: property.auction_round_status?.bidding_ended ? "#fdba74" : undefined,
              }}
            >
              🛡️ {property.auction_round_status?.label ?? "Status unavailable"}
            </span>
            {Boolean((property.extra_data as any)?.price_drop_pct) && (
              <span className="bn-pill" style={{ background: "#ecfdf5", color: "#047857", fontWeight: 700, border: "1px solid #10b981" }}>
                🔻 Price Reduced by {(property.extra_data as any)?.price_drop_pct}% (Round {(property.extra_data as any)?.auction_round || 2})
              </span>
            )}
            <span
              className="bn-pill"
              style={{
                background:
                  assessmentLabel === "No major concerns identified in the available documents"
                    ? "#ecfdf5"
                    : assessmentLabel === "Important risks identified"
                      ? "#fef2f2"
                      : assessmentLabel === "Insufficient information"
                        ? "#fffbeb"
                        : "#eff6ff",
                color:
                  assessmentLabel === "No major concerns identified in the available documents"
                    ? "#065f46"
                    : assessmentLabel === "Important risks identified"
                      ? "#991b1b"
                      : assessmentLabel === "Insufficient information"
                        ? "#92400e"
                        : "#1e40af",
                border: "1px solid currentColor",
                fontWeight: 600,
              }}
            >
              🛡️ {assessmentLabel}
            </span>
          </div>
        </div>

        <h1 className="bn-detail-title">{propertyTitle(property)}</h1>
        <p className="muted">{[...new Set([property.locality, property.city, property.district, property.state, property.pincode].filter(Boolean))].join(", ")}</p>
        <details className="property-legal-description">
          <summary>Show full legal description</summary>
          <p>{property.address}</p>
        </details>

        {property.property_images && property.property_images.length > 0 && (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10, margin: "18px 0" }}>
            {property.property_images.map((src, index) => (
              <a key={src} href={src} target="_blank" rel="noreferrer" style={{ display: "block", height: 180, overflow: "hidden", borderRadius: 10, background: "var(--bg-input)" }}>
                <img src={src} alt={`Property view ${index + 1}`} loading="lazy" style={{ width: "100%", height: "100%", objectFit: "cover" }} />
              </a>
            ))}
          </div>
        )}

        {photoAttachments.map((photo) => (
          <p key={photo.document_id ?? photo.source_url}>
            {photo.document_id && <img src={propertyPhotoPreview(photo.document_id)} alt="Bank property photograph" loading="lazy"
              style={{ display: "block", maxWidth: "100%", maxHeight: 360, marginBottom: 8 }}
              onError={(event) => { event.currentTarget.style.display = "none"; }} />}
            <a href={photo.source_url ?? undefined} target="_blank" rel="noopener noreferrer">
              Open bank photographs{photo.filename && ` (${photo.filename})`}
            </a>
          </p>
        ))}
        {!property.property_images?.length && photoAttachments.length === 0 && (
          <p className="muted">Source photo unavailable</p>
        )}

        {Boolean(property.extra_data?.auction_financial_review) && (property.reserve_price == null || property.emd == null) && (
          <p className="muted">The scanned notice requires review to confirm the reserve price and EMD for this lot.</p>
        )}

        <div className="bn-detail-kpi-ribbon">
          <div className="bn-detail-kpi-item">
            <span>Reserve Price</span>
            <strong>{formatINR(property.reserve_price)}</strong>
          </div>

          <div className="bn-detail-kpi-item">
            <span>EMD{emdPercentage ? ` (${emdPercentage})` : ""}</span>
            <strong>{formatINR(property.emd)}</strong>
          </div>

          <div className="bn-detail-kpi-item">
            <span>Reserve Price / Sq Ft</span>
            <strong>
              {reserveRate}
            </strong>
          </div>

          <div className="bn-detail-kpi-item">
            <span>{property.extra_data?.bundled_assets ? "Flat area" : "Property area"}</span>
            <strong>{property.area_sqft
              ? `${property.area_sqft.toLocaleString("en-IN")} sq ft`
              : typeof property.extra_data?.source_area_label === "string" ? property.extra_data.source_area_label : "Not recorded"}</strong>
          </div>

          {typeof property.extra_data?.garage_area_sqft === "number" && (
            <div className="bn-detail-kpi-item">
              <span>Included garage</span>
              <strong>{property.extra_data.garage_area_sqft} sq ft</strong>
            </div>
          )}

          <div className="bn-detail-kpi-item">
            <span>Survey / Khasra No</span>
            <strong>{property.survey_number ?? "Refer Title"}</strong>
            {property.property_unique_id && (
              <small style={{ display: "block", fontSize: 11, color: "var(--text-secondary)", marginTop: 2, fontWeight: 500 }}>
                Bank Ref: {property.property_unique_id}
              </small>
            )}
          </div>
        </div>

        {/* Four Structured Intelligence Sections */}
        <section className="official-particulars-section" style={{ marginTop: 24 }}>
          <h3>A. Financial Intelligence</h3>
          <div className="info-grid">
            {areaBreakdown?.plinth_area_sqm != null && (
              <div>
                <strong>Plinth area (built-up)</strong>
                <span>
                  {areaBreakdown.plinth_area_sqft ? `${areaBreakdown.plinth_area_sqft.toLocaleString()} sq ft` : ""}
                  {` (${areaBreakdown.plinth_area_sqm} sq m)`}
                </span>
              </div>
            )}
            <div><strong>Increment amount</strong><span>{formatINR(property.increment_amount)}</span></div>
            <div>
              <strong>Bank recovery demand (Sec 13(2))</strong>
              <span>
                {borrowerDebt
                  ? borrowerDebt
                  : analysis?.extraction_verified
                    ? "Not specified in notice"
                    : "Verify in Sale Notice PDF"}
                {borrowerDebt && (
                  <small style={{ display: "block", fontSize: 11, color: "var(--text-secondary)", marginTop: 2 }}>
                    Borrower loan recovered from auction proceeds — not assumed by buyer
                  </small>
                )}
              </span>
            </div>
            <div>
              <strong>Disclosed third-party dues (Rule 8(6))</strong>
              <span style={thirdPartyDues ? { color: "#b45309", fontWeight: 700 } : undefined}>
                {thirdPartyDues
                  ? thirdPartyDues
                  : analysis?.extraction_verified
                    ? "None disclosed in verified notice"
                    : "Not yet extracted — verify in Sale Notice PDF"}
                {thirdPartyDues && (
                  <small style={{ display: "block", fontSize: 11, color: "#92400e", fontWeight: 500, marginTop: 2 }}>
                    Direct buyer risk — verify exact unit apportionment &amp; clearance before bidding
                  </small>
                )}
              </span>
            </div>
          </div>
          <div style={{ marginTop: 12, padding: "10px 14px", background: "var(--bg-input, #f3f4f6)", borderRadius: 8, fontSize: 13, color: "var(--text-secondary, #4b5563)" }}>
            ℹ️ <strong>Market Valuation:</strong> Market valuation unavailable — verified comparable transaction data is not available.
          </div>
        </section>

        <section className="official-particulars-section" style={{ marginTop: 24 }}>
          <h3>B. Auction Intelligence</h3>
          <div className="info-grid">
            <div><strong>Bank name</strong><span>{property.bank_name || "Not disclosed"}</span></div>
            <div><strong>Branch</strong><span>{property.branch_name || "Not disclosed"}</span></div>
            <div><strong>Auction status</strong><span>{property.auction_round_status?.label ?? "Status unavailable"}</span></div>
            <div><strong>Auction starts</strong><span>{formatAuctionDate(property.auction_round_status?.auction_start_at ?? property.auction_date)}</span></div>
            <div><strong>Auction ends</strong><span>{property.auction_round_status?.closing_time_confirmed ? formatAuctionDate(property.auction_round_status.auction_close_at) : "Closing time unconfirmed"}</span></div>
            <div><strong>EMD deadline</strong><span>{formatAuctionDate(property.auction_round_status?.emd_deadline_at)}</span></div>
            {property.auction_round_status?.previous_round_id && (
              <div><strong>Auction history</strong><Link to={`/properties/${property.auction_round_status.previous_round_id}`}>Previous auction round</Link></div>
            )}
            <div><strong>Inspection window</strong><span>{property.inspection_start || property.inspection_end
              ? `${formatAuctionDate(property.inspection_start)} – ${formatAuctionDate(property.inspection_end)}`
              : "Not specified"}</span></div>
            <div><strong>Auction platform / portal</strong><span>{String(analysis?.auction_platform || property.extra_data?.auctionPlatform || "e-Auction portal")}</span></div>
            <div><strong>Contact details</strong><span>{String(analysis?.contact_details || property.extra_data?.contactPerson || property.extra_data?.branchAddress || "Refer bank notice")}</span></div>
          </div>
          <div style={{ marginTop: 18, display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
            <PropertySourceLinks property={property} />
            <button
              type="button"
              className="desk-btn-primary"
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                padding: "10px 16px",
                borderRadius: 8,
                fontSize: 14,
                fontWeight: 600,
                cursor: "pointer",
                background: "var(--bg-card)",
                border: "1px solid var(--border-subtle)",
                color: "var(--text-primary)",
              }}
              onClick={() => openAnalyst(Number(id), property?.address, `Who is the authorized officer and what are the contact details for ${property?.bank_name || "the bank"} for this auction?`)}
            >
              💬 Ask Bank Contact in Chat
            </button>
          </div>

          {!property.source_notice_url && Boolean(property.sources?.length) && (
            <div
              style={{
                marginTop: 14,
                padding: "12px 16px",
                background: "#fffbeb",
                border: "1px solid #fde68a",
                borderRadius: 8,
                fontSize: 13,
                color: "#92400e",
                lineHeight: 1.5,
              }}
            >
              The attached records are available in the document list below.
            </div>
          )}
        </section>

        <section className="official-particulars-section" style={{ marginTop: 24 }}>
          <h3>C. Property and Legal Intelligence</h3>
          <div className="info-grid">
            <div><strong>Possession type</strong><span>{property.possession_type || "Not specified"}</span></div>
            <div>
              <strong>Disclosed encumbrances</strong>
              <span>
                {analysis?.disclosed_encumbrances && analysis.disclosed_encumbrances.length > 0
                  ? analysis.disclosed_encumbrances.join("; ")
                  : "Not verified"}
              </span>
            </div>
            <div><strong>Pending litigation</strong><span>{analysis?.pending_litigation && analysis.pending_litigation.length > 0 ? analysis.pending_litigation.join("; ") : "Not verified"}</span></div>
            <div><strong>Title considerations</strong><span>{analysis?.title_concerns && analysis.title_concerns.length > 0 ? analysis.title_concerns.join("; ") : "Verify 30-year Form 15 EC & CERSAI"}</span></div>
            {analysis?.boundaries && (
              <div><strong>Published boundaries</strong><span>{analysis.boundaries}</span></div>
            )}
            <div><strong>Property discrepancies</strong><span>{analysis?.property_discrepancies && analysis.property_discrepancies.length > 0 ? analysis.property_discrepancies.join("; ") : "Not recorded"}</span></div>
          </div>
          {Boolean(analysis?.bank_conditions?.length) && (
            <details className="property-condition-details">
              <summary>Recorded bank conditions</summary>
              <ul>
                {analysis?.bank_conditions?.map((condition) => <li key={condition}>{condition}</li>)}
              </ul>
            </details>
          )}
        </section>

        <section className="official-particulars-section" style={{ marginTop: 24 }}>
          <h3>D. Transparent Assessment</h3>
          <div style={{ marginBottom: 12 }}>
            <span
              style={{
                display: "inline-block",
                padding: "6px 12px",
                borderRadius: 6,
                fontWeight: 700,
                fontSize: 14,
                background:
                  assessmentLabel === "No major concerns identified in the available documents"
                    ? "#ecfdf5"
                    : assessmentLabel === "Important risks identified"
                      ? "#fef2f2"
                      : assessmentLabel === "Insufficient information"
                        ? "#fffbeb"
                        : "#eff6ff",
                color:
                  assessmentLabel === "No major concerns identified in the available documents"
                    ? "#065f46"
                    : assessmentLabel === "Important risks identified"
                      ? "#991b1b"
                      : assessmentLabel === "Insufficient information"
                        ? "#92400e"
                        : "#1e40af",
              }}
            >
              Assessment Label: {assessmentLabel}
            </span>
          </div>

          {analysis?.important_concerns && analysis.important_concerns.length > 0 && (
            <div style={{ marginBottom: 10 }}>
              <strong style={{ fontSize: 13 }}>Important concerns identified:</strong>
              <ul style={{ paddingLeft: 18, fontSize: 13, margin: "4px 0" }}>
                {analysis.important_concerns.map((c) => <li key={c}>{c}</li>)}
              </ul>
            </div>
          )}

          {analysis?.missing_information && analysis.missing_information.length > 0 && (
            <div style={{ marginBottom: 10 }}>
              <strong style={{ fontSize: 13 }}>Missing information in notice:</strong>
              <ul style={{ paddingLeft: 18, fontSize: 13, margin: "4px 0" }}>
                {analysis.missing_information.map((m) => <li key={m}>{m}</li>)}
              </ul>
            </div>
          )}

          {analysis?.possession_concerns && analysis.possession_concerns.length > 0 && (
            <div style={{ marginBottom: 10 }}>
              <strong style={{ fontSize: 13 }}>Possession considerations:</strong>
              <ul style={{ paddingLeft: 18, fontSize: 13, margin: "4px 0" }}>
                {analysis.possession_concerns.map((p) => <li key={p}>{p}</li>)}
              </ul>
            </div>
          )}
        </section>

        <section className="official-documents-section" style={{ marginTop: 24 }}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10, marginBottom: 10 }}>
            <h3 style={{ margin: 0 }}>E. Official Auction Documents &amp; Extracted Evidence</h3>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 10px",
                  borderRadius: 999,
                  fontSize: 12,
                  fontWeight: 600,
                  background: analysis?.extraction_verified ? "#ecfdf5" : "#fffbeb",
                  color: analysis?.extraction_verified ? "#065f46" : "#92400e",
                  border: `1px solid ${analysis?.extraction_verified ? "#a7f3d0" : "#fde68a"}`,
                }}
              >
                {analysis?.extraction_verified
                  ? `✅ Verified Extraction (${evidence.length} evidence fields)`
                  : "⚠️ Manual PDF Review Recommended"}
              </span>
              {evidence.length > 0 && (
                <button
                  type="button"
                  onClick={() => setShowEvidence((prev) => !prev)}
                  style={{
                    padding: "4px 10px",
                    borderRadius: 6,
                    fontSize: 12,
                    fontWeight: 600,
                    background: "var(--bg-card)",
                    color: "var(--text-primary)",
                    border: "1px solid var(--border-subtle)",
                    cursor: "pointer",
                  }}
                >
                  {showEvidence ? "Hide Provenance" : "Inspect Extracted Fields"}
                </button>
              )}
            </div>
          </div>
          {documentsLoading && <p className="muted">Loading documents…</p>}
          {!documentsLoading && documents.length === 0 && (
            <p className="muted">
              No documents linked to this property yet. Import a sale notice or run
              ingestion to attach PDFs.
            </p>
          )}
          {!documentsLoading && documents.length > 0 && (
            <ul className="document-list">
              {documents.map((doc) => {
                const badge = getDocumentBadgeInfo(doc.document_type, doc.title, doc.filename);
                const isPdf =
                  (doc.mime_type && doc.mime_type.includes("pdf")) ||
                  (doc.filename && doc.filename.toLowerCase().endsWith(".pdf")) ||
                  (doc.source_url && doc.source_url.toLowerCase().includes(".pdf"));
                const fileHref = `${api.defaults.baseURL}/documents/${doc.id}/file`;
                const pdfHref =
                  isPdf && doc.source_url && doc.source_url.toLowerCase().includes(".pdf")
                    ? doc.source_url
                    : isPdf
                      ? fileHref
                      : null;
                const rotatedHref = `${api.defaults.baseURL}/documents/${doc.id}/file?rotate=180`;
                const directSourceLink = doc.source_url;
                const isVernacular =
                  doc.document_type === "record_of_rights" ||
                  (doc.title && (doc.title.toLowerCase().includes("ror") || doc.title.toLowerCase().includes("odia") || doc.title.toLowerCase().includes("telugu") || doc.title.toLowerCase().includes("hindi")));

                return (
                  <li key={doc.id} className="document-row">
                    <div>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
                        <span
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            padding: "3px 8px",
                            borderRadius: 6,
                            fontSize: 12,
                            fontWeight: 700,
                            background: badge.bg,
                            color: badge.color,
                            border: `1px solid ${badge.borderColor}`,
                          }}
                        >
                          {badge.icon} {badge.label}
                        </span>
                        {isVernacular && (
                          <span
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 3,
                              padding: "2px 6px",
                              borderRadius: 4,
                              fontSize: 11,
                              fontWeight: 600,
                              background: "#fef3c7",
                              color: "#92400e",
                              border: "1px solid #fde68a",
                            }}
                          >
                            🌐 Vernacular
                          </span>
                        )}
                        {badge.isUpsideDown && (
                          <span
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 3,
                              padding: "2px 6px",
                              borderRadius: 4,
                              fontSize: 11,
                              fontWeight: 600,
                              background: "#ecfdf5",
                              color: "#065f46",
                              border: "1px solid #a7f3d0",
                            }}
                          >
                            ✅ Auto-rotated upright (180°)
                          </span>
                        )}
                      </div>
                      <strong style={{ fontSize: 14 }}>
                        {doc.title || doc.filename || doc.document_type}
                      </strong>
                      <div className="muted tiny" style={{ marginTop: 2 }}>
                        {doc.source_name}
                        {doc.filename ? ` · ${doc.filename}` : ""}
                      </div>
                    </div>
                    <div className="document-actions" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      {pdfHref && (
                        <a
                          className="doc-btn"
                          href={pdfHref}
                          target="_blank"
                          rel="noreferrer"
                        >
                          Open PDF
                        </a>
                      )}
                      {(badge.isUpsideDown || doc.document_type === "record_of_rights") && (
                        <a
                          className="doc-btn secondary"
                          href={rotatedHref}
                          target="_blank"
                          rel="noreferrer"
                          title="Open 180° auto-rotated upright PDF"
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            fontWeight: 600,
                          }}
                        >
                          🔄 Rotate 180°
                        </a>
                      )}
                      {directSourceLink && (
                        <a
                          className="doc-btn secondary"
                          href={directSourceLink}
                          target="_blank"
                          rel="noreferrer"
                        >
                          Listing Page
                        </a>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
          {showEvidence && evidence.length > 0 && (
            <div style={{ marginTop: 14, padding: 12, borderRadius: 8, background: "var(--bg-input, #f8fafc)", border: "1px solid var(--border-subtle)" }}>
              <strong style={{ display: "block", fontSize: 12, marginBottom: 8, textTransform: "uppercase", letterSpacing: 0.4 }}>
                Field-Level Document Provenance
              </strong>
              <div style={{ display: "grid", gap: 6, fontSize: 13 }}>
                {evidence.map((ev) => (
                  <div key={ev.id} style={{ display: "flex", justifyContent: "space-between", gap: 12, borderBottom: "1px solid var(--border-subtle)", paddingBottom: 4 }}>
                    <span style={{ fontWeight: 600 }}>{ev.field.replace(/_/g, " ")}</span>
                    <span style={{ textAlign: "right" }}>
                      {ev.value}
                      {ev.page_number ? <small className="muted"> (p. {ev.page_number})</small> : null}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

export default PropertyDetails;
