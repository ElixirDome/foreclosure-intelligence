import { formatAuctionDate, formatINR, formatPercent, propertyLocality, propertyPhotoAttachments, propertyPhotoPreview, propertyTitle } from "../api/propertyFormat";
import type { Property } from "../api/types";
import { useEffect, useState, useRef } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import api from "../api/client";
import { useAnalyst } from "../context/AnalystContext";
import OnboardingModal from "../components/OnboardingModal";
import PropertySourceLinks from "../components/PropertySourceLinks";

interface PropertyResponse {
  items: Property[];
  page: number;
  limit: number;
  total: number;
  pages: number;
}

type InventoryView = "all" | "open" | "past" | "residential" | "commercial" | "favs" | "physical" | "photos";
type RoundFilter = "" | "upcoming" | "live" | "registration_open" | "sold" | "unsold" | "outcome_unknown" | "cancelled";

const emptyFilters = { city: "", locality: "", minArea: "", maxArea: "", dateAdded: "", auctionFrom: "", auctionTo: "" };
const openFilters = [["upcoming", "Upcoming"], ["live", "Live now"], ["registration_open", "Registration open"]] as const;
const pastFilters = [["sold", "Sold"], ["unsold", "Unsold"], ["outcome_unknown", "Outcome unknown"], ["cancelled", "Cancelled"]] as const;

function savedRoundFilter(params: URLSearchParams, view: InventoryView): RoundFilter {
  const selected = (view === "past" ? pastFilters : openFilters).find(([value]) => value === params.get("round_filter"));
  return selected?.[0] ?? "";
}
function Dashboard() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { openAnalyst } = useAnalyst();

  // Onboarding & Preferences State
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    return (localStorage.getItem("fc_theme") as "dark" | "light") || "dark";
  });

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("fc_theme", theme);
  }, [theme]);

  function toggleTheme() {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }

  // Favorites System
  const [favorites, setFavorites] = useState<number[]>(() => {
    try {
      const saved = localStorage.getItem("fc_favorites");
      return saved ? JSON.parse(saved) : [];
    } catch {
      return [];
    }
  });

  function toggleFavorite(id: number, e: React.MouseEvent) {
    e.preventDefault();
    e.stopPropagation();
    setFavorites((prev) => {
      const next = prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id];
      localStorage.setItem("fc_favorites", JSON.stringify(next));
      return next;
    });
  }

  // Quick Filter Stories
  const legacySold = ["tab", "view", "inventory", "status"].some((key) => searchParams.get(key) === "sold");
  const [activeView, setActiveView] = useState<InventoryView>(legacySold || searchParams.get("tab") === "past" ? "past" : "open");
  const [roundFilter, setRoundFilter] = useState<RoundFilter>(legacySold ? "sold" : savedRoundFilter(searchParams, activeView));

  useEffect(() => {
    if (!legacySold) {
      const tab = searchParams.get("tab");
      if (tab === "open" || tab === "past") {
        setActiveView(tab);
        setRoundFilter(savedRoundFilter(searchParams, tab));
        setPage(1);
      }
      return;
    }
    setActiveView("past");
    setRoundFilter("sold");
    const next = new URLSearchParams(searchParams);
    for (const key of ["view", "inventory", "status"]) {
      if (next.get(key) === "sold") next.delete(key);
    }
    next.set("tab", "past");
    next.set("round_filter", "sold");
    setSearchParams(next, { replace: true });
  }, [legacySold, searchParams, setSearchParams]);

  // Check if user needs onboarding or analyst open requested
  useEffect(() => {
    if (searchParams.get("analyst") === "open") {
      openAnalyst();
    }

    api.get("/auth/me/preferences")
      .then((res) => {
        if (res.data) {
          if (res.data.onboarding_completed === false) {
            setOnboardingOpen(true);
          }
        }
      })
      .catch(() => {
        // Dev / unauthenticated fallback
      });
  }, [searchParams]);

  function handleOnboardingComplete() {
    setOnboardingOpen(false);
  }

  function handleLogout() {
    localStorage.removeItem("access_token");
    navigate("/login");
  }

  const [properties, setProperties] = useState<Property[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [filterDraft, setFilterDraft] = useState(emptyFilters);
  const [filters, setFilters] = useState(emptyFilters);
  const [cities, setCities] = useState<string[]>([]);
  const [localities, setLocalities] = useState<string[]>([]);
  const [filterError, setFilterError] = useState("");
  const filterCity = filterDraft.city;
  const [order, setOrder] = useState<"asc" | "desc">("asc");
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(0);
  const [summary, setSummary] = useState({
    total_properties: 0,
    upcoming_auctions: 0,
    properties_with_estimates: 0,
    residential: 0,
    commercial: 0,
    sold: 0,
    past_auctions: 0,
    with_photos: 0,
  });

  const appliedParams = useRef<Record<string, string | number | boolean> | null>(null);
  const listRequestId = useRef(0);
  const listLoading = useRef(false);
  const refreshList = useRef<(() => Promise<void>) | null>(null);

  const savedIds = activeView === "favs" ? favorites.join(",") : undefined;

  useEffect(() => {
    const controller = new AbortController();
    api.get<{ cities: string[] }>("/properties/locations", { signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setCities(data.cities ?? []); })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    setLocalities([]);
    if (!filterCity) return;
    const controller = new AbortController();
    api.get<{ localities: string[] }>("/properties/locations", {
      params: { city: filterCity }, signal: controller.signal,
    })
      .then(({ data }) => { if (!controller.signal.aborted) setLocalities(data.localities ?? []); })
      .catch(() => {});
    return () => controller.abort();
  }, [filterCity]);

  useEffect(() => {
    const exactLot = /^(?:lot\s+)?#?\s*\d{1,10}$/i.test(search);
    const params: Record<string, string | number | boolean> = {
      page,
      limit: 20,
      sort_by: "price",
      order,
      inventory: exactLot || activeView === "all" || activeView === "favs" || activeView === "photos" ? "all" : activeView === "past" ? "past" : "open",
    };
    if (search) params.search = search;
    if (!exactLot) {
      if (roundFilter) params.round_filter = roundFilter;
      if (filters.city) params.city = filters.city;
      if (filters.locality) params.locality = filters.locality;
      if (filters.minArea) params.min_area = Number(filters.minArea);
      if (filters.maxArea) params.max_area = Number(filters.maxArea);
      if (filters.dateAdded) params.date_added = filters.dateAdded;
      if (filters.auctionFrom) params.auction_date_from = filters.auctionFrom;
      if (filters.auctionTo) params.auction_date_to = filters.auctionTo;
      if (activeView === "residential" || activeView === "commercial") params.property_type = activeView;
      if (activeView === "physical") params.physical_only = true;
      if (activeView === "photos") params.with_photos = true;
      if (savedIds !== undefined) params.property_ids = savedIds;
    }

    const controller = new AbortController();
    const requestId = ++listRequestId.current;
    appliedParams.current = params;
    listLoading.current = true;
    setLoading(true);
    setError("");

    api.get<PropertyResponse>("/properties/", { params, signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted || requestId !== listRequestId.current) return;
        if (page > Math.max(data.pages, 1)) {
          setPage(Math.max(data.pages, 1));
          return;
        }
        setProperties(data.items);
        setTotal(data.total);
        setPages(data.pages);
      })
      .catch((err) => {
        if (controller.signal.aborted || requestId !== listRequestId.current) return;
        console.error(err);
        setError("Could not load properties.");
      })
      .finally(() => {
        if (!controller.signal.aborted && requestId === listRequestId.current) {
          listLoading.current = false;
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [page, order, search, activeView, savedIds, filters, roundFilter]);

  // Real-Time Live Feed & Streaming State
  const [streamStatus, setStreamStatus] = useState<"live" | "reconnecting" | "polling">("polling");
  const [justAddedIds, setJustAddedIds] = useState<number[]>([]);
  // Live SSE Connection with Adaptive Polling Fallback
  useEffect(() => {
    let eventSource: EventSource | null = null;
    let fallbackInterval: number | null = null;
    let isMounted = true;

    async function refreshCurrentPage() {
      const params = appliedParams.current;
      if (!params || listLoading.current) return;
      const requestId = ++listRequestId.current;

      const [propertiesResult, summaryResult] = await Promise.allSettled([
        api.get<PropertyResponse>("/properties/", { params }),
        api.get("/properties/summary"),
      ]);
      if (!isMounted || requestId !== listRequestId.current) return;
      if (propertiesResult.status === "fulfilled") {
        const lastPage = Math.max(propertiesResult.value.data.pages, 1);
        if (Number(params.page) > lastPage) {
          setPage(lastPage);
          return;
        }
        // Reconcile existing rows too; updates must not wait for a new property ID.
        setProperties(propertiesResult.value.data.items);
        setTotal(propertiesResult.value.data.total);
        setPages(propertiesResult.value.data.pages);
      }
      if (summaryResult.status === "fulfilled") {
        setSummary(summaryResult.value.data);
      }
    }

    function startPollingFallback() {
      if (fallbackInterval) return;
      setStreamStatus("polling");
      fallbackInterval = window.setInterval(() => {
        void refreshCurrentPage();
      }, 15000);
    }

    function stopPollingFallback() {
      if (fallbackInterval) {
        clearInterval(fallbackInterval);
        fallbackInterval = null;
      }
    }

    function connectSSE() {
      const token = localStorage.getItem("access_token");
      if (!token) {
        startPollingFallback();
        return;
      }

      const baseUrl = (api.defaults.baseURL ?? "/api").replace(/\/+$/, "");
      const sseUrl = `${baseUrl}/properties/stream?token=${encodeURIComponent(token)}`;

      try {
        eventSource = new EventSource(sseUrl);

        eventSource.onopen = () => {
          if (!isMounted) return;
          setStreamStatus("live");
          stopPollingFallback();
          void refreshCurrentPage();
        };

        eventSource.addEventListener("connected", () => {
          if (!isMounted) return;
          setStreamStatus("live");
          stopPollingFallback();
        });

        eventSource.addEventListener("ping", () => {
          if (!isMounted) return;
          setStreamStatus("live");
        });

        eventSource.addEventListener("property_created", async (event: MessageEvent) => {
          try {
            const data = JSON.parse(event.data);
            const propId = Number(data.property_id || data.id);
            if (!isMounted || !propId) return;

            setJustAddedIds((prev) => (prev.includes(propId) ? prev : [...prev, propId]));
            window.setTimeout(() => {
              if (isMounted) setJustAddedIds((prev) => prev.filter((id) => id !== propId));
            }, 8000);
            await refreshCurrentPage();
          } catch (err) {
            console.error("Could not refresh the new property.", err);
          }
        });

        const refreshListings = () => { void refreshCurrentPage(); };
        eventSource.addEventListener("property_updated", refreshListings);
        eventSource.addEventListener("property_deleted", refreshListings);

        eventSource.onerror = () => {
          if (!isMounted) return;
          setStreamStatus("reconnecting");
          startPollingFallback();
        };
      } catch (err) {
        console.error("Failed to connect SSE:", err);
        startPollingFallback();
      }
    }

    refreshList.current = refreshCurrentPage;
    connectSSE();
    const statusInterval = window.setInterval(() => {
      if (eventSource && eventSource.readyState === EventSource.OPEN) void refreshCurrentPage();
    }, 15000);

    return () => {
      isMounted = false;
      refreshList.current = null;
      if (eventSource) {
        eventSource.close();
      }
      stopPollingFallback();
      clearInterval(statusInterval);
    };
  }, []);

  useEffect(() => {
    const now = Date.now();
    const nearest = Math.min(...properties.flatMap(({ auction_round_status: round }) =>
      [round?.auction_start_at, round?.auction_close_at]
        .map((value) => value ? Date.parse(value) : NaN)
        .filter((time) => time > now)),
    );
    if (!Number.isFinite(nearest) || nearest - now > 2_147_483_647) return;
    const timer = window.setTimeout(() => void refreshList.current?.(), nearest - now + 50);
    return () => window.clearTimeout(timer);
  }, [properties]);

  useEffect(() => {
    api.get("/properties/summary")
      .then((response) => setSummary(response.data))
      .catch((err) => console.error("Could not load summary:", err));
  }, []);

  function selectView(view: InventoryView) {
    setActiveView(view);
    setRoundFilter("");
    setPage(1);
    const next = new URLSearchParams(searchParams);
    next.delete("round_filter");
    if (view === "open" || view === "past") next.set("tab", view);
    else next.delete("tab");
    setSearchParams(next);
  }

  function selectRoundFilter(filter: RoundFilter) {
    setRoundFilter(filter);
    setPage(1);
    const next = new URLSearchParams(searchParams);
    next.set("tab", activeView);
    if (filter) next.set("round_filter", filter);
    else next.delete("round_filter");
    setSearchParams(next);
  }

  function searchProperties(event: React.FormEvent) {
    event.preventDefault();
    setPage(1);
    setSearch(searchInput.trim());
  }

  function applyFilters(event: React.FormEvent) {
    event.preventDefault();
    if (filterDraft.minArea && filterDraft.maxArea && Number(filterDraft.minArea) > Number(filterDraft.maxArea)) {
      setFilterError("Minimum area must be at most maximum area.");
      return;
    }
    if (filterDraft.auctionFrom && filterDraft.auctionTo && filterDraft.auctionFrom > filterDraft.auctionTo) {
      setFilterError("Auction date From must be on or before To.");
      return;
    }
    setFilterError("");
    setFilters({ ...filterDraft, locality: filterDraft.locality.trim() });
    setPage(1);
  }

  function clearFilters() {
    setFilterDraft(emptyFilters);
    setFilters(emptyFilters);
    if (roundFilter) selectRoundFilter("");
    setFilterError("");
    setPage(1);
  }

  const inventoryButtons: { view: InventoryView; label: string; count?: number }[] = [
    { view: "all", label: "All Properties", count: summary.total_properties },
    { view: "open", label: "Open Auctions", count: summary.upcoming_auctions },
    { view: "residential", label: "Residential", count: summary.residential },
    { view: "commercial", label: "Commercial", count: summary.commercial },
    { view: "past", label: "Past Auctions", count: summary.past_auctions },
    { view: "favs", label: "Saved Properties", count: favorites.length },
    { view: "physical", label: "Physical Possession" },
    { view: "photos", label: "With Photos", count: summary.with_photos },
  ];

  return (
    <div className="page" style={{ padding: "0 16px 40px" }}>
      {/* Instagram-Style Sticky Frosted Header */}
      <nav className="ig-navbar">
        <div className="ig-nav-inner">
          <Link to="/dashboard" className="ig-nav-brand">
            <span style={{ fontSize: 24 }}>⚡</span>
            <span className="ig-brand-gradient">FORECLOSURE.AI</span>
          </Link>

          <div className="ig-nav-actions">
            {/* Live Feed Status Pill */}
            <div
              className={`ig-live-pill ${streamStatus}`}
              title={
                streamStatus === "live"
                  ? "Real-time updates active via Server-Sent Events"
                  : streamStatus === "reconnecting"
                  ? "Reconnecting to real-time event stream..."
                  : "Fallback background polling active (15s)"
              }
            >
              <span
                className={`ig-live-dot ${
                  streamStatus === "live" ? "green" : streamStatus === "reconnecting" ? "amber" : "gray"
                }`}
              />
              <span>{streamStatus === "live" ? "Live Feed" : streamStatus === "reconnecting" ? "Reconnecting" : "Polling"}</span>
            </div>

            <Link to="/admin/import" className="ig-nav-pill">
              <span>📡</span>
              <span>Bank Sources</span>
            </Link>

            <button
              type="button"
              className="ig-theme-toggle"
              onClick={toggleTheme}
              title={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
            >
              {theme === "dark" ? "☀️" : "🌙"}
            </button>

            <button
              type="button"
              className="ig-nav-pill"
              onClick={handleLogout}
              style={{ color: "#ef4444" }}
              title="Logout"
            >
              <span>🚪</span>
              <span>Sign Out</span>
            </button>
          </div>
        </div>
      </nav>

      <div className="banknet-kpi-grid" role="group" aria-label="Filter auction inventory" style={{ marginBottom: 20 }}>
        {inventoryButtons.map(({ view, label, count }) => (
          <button
            type="button"
            key={view}
            className="banknet-kpi-card dashboard-inventory-button"
            aria-label={count === undefined ? label : `${label}, ${count}`}
            aria-pressed={activeView === view}
            onClick={() => selectView(view)}
          >
            <span className="banknet-kpi-label">{label}</span>
            {count !== undefined && <strong className="banknet-kpi-val">{count}</strong>}
          </button>
        ))}
      </div>

      {(activeView === "open" || activeView === "past") && (
        <div className="dashboard-round-filters" role="group" aria-label="Filter auction status">
          <button type="button" className="dashboard-source-button secondary" aria-pressed={roundFilter === ""}
            onClick={() => selectRoundFilter("")}>All statuses</button>
          {(activeView === "open" ? openFilters : pastFilters).map(([value, label]) => (
            <button key={value} type="button" className="dashboard-source-button secondary" aria-pressed={roundFilter === value}
              onClick={() => selectRoundFilter(value)}>{label}</button>
          ))}
        </div>
      )}

      <form className="filters dashboard-search" role="search" onSubmit={searchProperties}>
        <label htmlFor="property-search">Find a property</label>
        <input
          id="property-search"
          type="search"
          placeholder="Search by lot number, property ID, or address"
          value={searchInput}
          onChange={(event) => setSearchInput(event.target.value)}
        />
        <button type="submit" className="dashboard-source-button">Search</button>
        {search && (
          <button
            type="button" className="dashboard-source-button secondary"
            onClick={() => { setSearchInput(""); setSearch(""); setPage(1); }}
          >
            Clear search
          </button>
        )}
        <label htmlFor="reserve-sort">Sort by reserve price</label>
        <select id="reserve-sort" value={order} onChange={(event) => {
          setOrder(event.target.value === "desc" ? "desc" : "asc");
          setPage(1);
        }}>
          <option value="asc">Reserve price: Low to high</option>
          <option value="desc">Reserve price: High to low</option>
        </select>
      </form>

      <form className="filters dashboard-filters" aria-label="Property filters" onSubmit={applyFilters}>
        <label>
          City
          <select value={filterDraft.city} onChange={(event) => {
            setFilterDraft({ ...filterDraft, city: event.target.value, locality: "" });
          }}>
            <option value="">Any city</option>
            {cities.map((city) => <option key={city}>{city}</option>)}
          </select>
        </label>
        <label>
          Locality / Neighborhood
          <input
            list="dashboard-localities"
            value={filterDraft.locality}
            onChange={(event) => setFilterDraft({ ...filterDraft, locality: event.target.value })}
          />
          <datalist id="dashboard-localities">
            {localities.map((locality) => <option key={locality} value={locality} />)}
          </datalist>
        </label>
        <fieldset>
          <legend>Property Area (sq ft)</legend>
          <div className="dashboard-area">
            <label>
              Minimum
              <input type="number" min="0" step="1" value={filterDraft.minArea}
                onChange={(event) => setFilterDraft({ ...filterDraft, minArea: event.target.value })} />
            </label>
            <label>
              Maximum
              <input type="number" min="0" step="1" value={filterDraft.maxArea}
                onChange={(event) => setFilterDraft({ ...filterDraft, maxArea: event.target.value })} />
            </label>
          </div>
        </fieldset>
        <label>
          Date Added
          <select value={filterDraft.dateAdded}
            onChange={(event) => setFilterDraft({ ...filterDraft, dateAdded: event.target.value })}>
            <option value="">Any date</option>
            <option value="today">Today</option>
            <option value="7">Last 7 days</option>
            <option value="30">Last 30 days</option>
            <option value="90">Last 90 days</option>
          </select>
        </label>
        <fieldset>
          <legend>Auction date</legend>
          <div className="dashboard-area">
            <label>From<input type="date" value={filterDraft.auctionFrom}
              onChange={(event) => setFilterDraft({ ...filterDraft, auctionFrom: event.target.value })} /></label>
            <label>To<input type="date" value={filterDraft.auctionTo}
              onChange={(event) => setFilterDraft({ ...filterDraft, auctionTo: event.target.value })} /></label>
          </div>
        </fieldset>
        <div className="dashboard-filter-actions">
          <button type="submit" className="dashboard-source-button">Apply Filters</button>
          <button type="button" className="dashboard-source-button secondary" onClick={clearFilters}>Clear Filters</button>
        </div>
        {filterError && <p className="error" role="alert">{filterError}</p>}
      </form>

      {loading && <p style={{ textAlign: "center", padding: 40, color: "var(--text-secondary)" }}>Loading properties feed...</p>}
      {error && <p className="error">{error}</p>}

      {!loading && !error && (
        <>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
            <h2 style={{ fontSize: "1.2rem", margin: 0, color: "var(--text-primary)" }}>
              {activeView === "favs" ? `Saved Favorites (${total})` : `${total} matching auction lots`}
            </h2>
            <span style={{ fontSize: 13, color: "var(--text-muted)" }}>
              Page {page} of {Math.max(pages, 1)}
            </span>
          </div>

          {properties.length === 0 && (
            <div style={{ textAlign: "center", padding: "60px 20px", background: "var(--bg-card)", border: "1px solid var(--border-subtle)", borderRadius: 16 }}>
              <span style={{ fontSize: 40, display: "block", marginBottom: 12 }}>
                {activeView === "favs" ? "💔" : "🔍"}
              </span>
              <h3 style={{ margin: "0 0 8px", color: "var(--text-primary)" }}>
                {activeView === "favs" ? "No saved properties matched" : "No auctions matched your filters"}
              </h3>
              <p style={{ color: "var(--text-secondary)", margin: 0 }}>
                {activeView === "favs"
                  ? "Click the heart icon (❤️) on any property card to save it to your watchlist."
                  : "Try a different lot number or address."}
              </p>
            </div>
          )}

          {/* Bank-auction marketplace listings */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(min(100%, 340px), 1fr))", gap: 20 }}>
            {properties.map((property) => {
              const bankName = property.bank_name || property.sources?.[0]?.source_name || "Bank auction";
              const locationText = propertyLocality(property);
              const isFavorited = favorites.includes(property.id);
              const isNewlyAdded = justAddedIds.includes(property.id);
              const photoAttachment = propertyPhotoAttachments(property)[0];
              const image = property.property_images?.[0] ?? propertyPhotoPreview(photoAttachment?.document_id);
              const emdPercentage = formatPercent(property.emd_percentage);
              const round = property.auction_round_status;
              return (
                <article key={property.id} className="property-card" style={{ overflow: "hidden", border: "1px solid var(--border-subtle)", borderRadius: 14, background: "var(--bg-card)", color: "var(--text-primary)", display: "flex", flexDirection: "column", minWidth: 0 }}>
                  <div style={{ position: "relative", height: 220, background: "var(--bg-input)" }}>
                    <div style={{ height: "100%", display: "grid", placeItems: "center", color: "var(--text-muted)" }}>
                      {photoAttachment?.source_url
                        ? <a href={photoAttachment.source_url} target="_blank" rel="noopener noreferrer">Open bank photographs</a>
                        : <span>Source photo unavailable</span>}
                    </div>
                    {image && <img key={image} src={image} alt={propertyTitle(property)} loading="lazy" style={{ position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: "cover", pointerEvents: "none" }} onError={(event) => { event.currentTarget.hidden = true; }} />}
                    <div style={{ position: "absolute", top: 12, left: 12, display: "flex", flexDirection: "column", gap: 4, zIndex: 2 }}>
                      <span style={{ background: round?.bidding_ended ? "rgba(194, 65, 12, 0.95)" : "rgba(15,23,42,.88)", color: "#fff", padding: "5px 10px", borderRadius: 6, fontSize: 12, fontWeight: 700 }}>
                        {round?.label || "Status unavailable"}
                      </span>
                      {Boolean((property as any)?.extra_data?.price_drop_pct) && (
                        <span style={{ background: "rgba(16, 185, 129, 0.95)", color: "#fff", padding: "3px 8px", borderRadius: 5, fontSize: 11, fontWeight: 700 }}>
                          🔻 -{(property as any)?.extra_data?.price_drop_pct}% Re-Auction
                        </span>
                      )}
                    </div>
                    <button type="button" onClick={(event) => toggleFavorite(property.id, event)} aria-label={isFavorited ? "Remove saved property" : "Save property"} style={{ position: "absolute", top: 10, right: 10, border: 0, borderRadius: "50%", width: 38, height: 38, background: "rgba(15,23,42,.88)", color: "#fff", cursor: "pointer", fontSize: 18 }}>{isFavorited ? "♥" : "♡"}</button>
                    {isNewlyAdded && <span style={{ position: "absolute", bottom: 10, left: 12, background: "#166534", color: "#fff", padding: "4px 8px", borderRadius: 5, fontSize: 11 }}>JUST ADDED</span>}
                  </div>
                  <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 12, flex: 1 }}>
                    <div><div style={{ fontSize: 12, color: "var(--text-secondary)", fontWeight: 700 }}>{bankName}{property.branch_name ? ` · ${property.branch_name}` : ""}</div><h3 className="property-card-title">{propertyTitle(property)}</h3></div>
                    <div className="property-card-locality">{locationText || "Location details not provided"}</div>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, padding: 12, borderRadius: 9, background: "var(--bg-input)" }}>
                      <div><div className="field-label" style={{ fontSize: 11 }}>RESERVE PRICE</div><strong style={{ fontSize: 18 }}>{formatINR(property.reserve_price)}</strong></div>
                      <div><div className="field-label" style={{ fontSize: 11 }}>EMD{emdPercentage ? ` (${emdPercentage})` : ""}</div><strong>{formatINR(property.emd)}</strong></div>
                    </div>
                    {Boolean(property.extra_data?.auction_financial_review) && (property.reserve_price == null || property.emd == null) && (
                      <p className="muted" style={{ margin: 0 }}>Verify the reserve price and EMD against the bank notice.</p>
                    )}
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "9px 12px", fontSize: 13 }}>
                      <div><span className="field-label" style={{ fontSize: 11 }}>Property type</span><div style={{ fontWeight: 500 }}>{property.property_type || "Not specified"}</div></div>
                      <div><span className="field-label" style={{ fontSize: 11 }}>Area</span><div style={{ fontWeight: 500 }}>{typeof property.extra_data?.source_area_label === "string" ? property.extra_data.source_area_label : property.area_sqft ? `${property.area_sqft.toLocaleString("en-IN")} sq ft` : "Not recorded"}</div></div>
                      <div><span className="field-label" style={{ fontSize: 11 }}>Possession</span><div style={{ fontWeight: 500 }}>{property.possession_type || "Not specified"}</div></div>
                      <div><span className="field-label" style={{ fontSize: 11 }}>Lot</span><div style={{ fontWeight: 500 }}>{property.id}</div></div>
                      {property.property_unique_id && <div><span className="field-label" style={{ fontSize: 11 }}>Bank property reference</span><div>{property.property_unique_id}</div></div>}
                      {property.auction_id && <div><span className="field-label" style={{ fontSize: 11 }}>Bank auction reference</span><div>{property.auction_id}</div></div>}
                      <div><span className="field-label" style={{ fontSize: 11 }}>Auction starts</span><div style={{ fontWeight: 500 }}>{formatAuctionDate(round?.auction_start_at ?? property.auction_date)}</div></div>
                      <div><span className="field-label" style={{ fontSize: 11 }}>Auction ends</span><div style={{ fontWeight: 500 }}>{round?.closing_time_confirmed ? formatAuctionDate(round.auction_close_at) : "Closing time unconfirmed"}</div></div>
                      <div><span className="field-label" style={{ fontSize: 11 }}>EMD deadline</span><div style={{ fontWeight: 500 }}>{formatAuctionDate(round?.emd_deadline_at)}</div></div>
                      <div><span className="field-label" style={{ fontSize: 11 }}>Inspection</span><div style={{ fontWeight: 500 }}>{property.inspection_start || property.inspection_end ? `${formatAuctionDate(property.inspection_start)} – ${formatAuctionDate(property.inspection_end)}` : "Not specified"}</div></div>
                    </div>
                    {property.reserve_price_per_sqft != null && (
                      <div style={{ color: "var(--accent-blue, #0095f6)", fontSize: 13, fontWeight: 600 }}>
                        Reserve rate: {formatINR(property.reserve_price_per_sqft)} / sq ft
                      </div>
                    )}
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: "auto", paddingTop: 8 }}>
                      <Link className="dashboard-source-button secondary" to={`/properties/${property.id}`}>Open property</Link>
                      {round?.previous_round_id && <Link className="dashboard-source-button secondary" to={`/properties/${round.previous_round_id}`}>Previous auction round</Link>}
                      <PropertySourceLinks property={property} />
                      <button className="dashboard-source-button secondary" type="button" onClick={() => openAnalyst(property.id, property.address)}>Ask analyst</button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>

          {/* Pagination */}
          <div className="pagination" style={{ marginTop: 24, justifyContent: "center" }}>
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => setPage((current) => current - 1)}
              style={{ background: "var(--bg-card)", color: "var(--text-primary)", border: "1px solid var(--border-subtle)", padding: "8px 16px", borderRadius: 8 }}
            >
              ← Previous
            </button>

            <span style={{ color: "var(--text-secondary)", margin: "0 14px", alignSelf: "center" }}>
              Page {page} of {Math.max(pages, 1)}
            </span>

            <button
              type="button"
              disabled={page >= pages || loading}
              onClick={() => setPage((current) => current + 1)}
              style={{ background: "var(--bg-card)", color: "var(--text-primary)", border: "1px solid var(--border-subtle)", padding: "8px 16px", borderRadius: 8 }}
            >
              Next →
            </button>
          </div>
        </>
      )}
      <OnboardingModal
        isOpen={onboardingOpen}
        onClose={() => setOnboardingOpen(false)}
        onComplete={handleOnboardingComplete}
      />
    </div>
  );
}

export default Dashboard;
