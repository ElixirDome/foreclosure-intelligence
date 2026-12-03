import { useState, useRef, useEffect, useEffectEvent } from "react";
import { Link, matchPath, useLocation } from "react-router-dom";
import api from "../api/client";
import { askRag } from "../api/rag";
import { formatAuctionDate, formatINR } from "../api/propertyFormat";
import type { RAGResponse } from "../api/types";
import { useAnalyst } from "../context/AnalystContext";
import CopyAuctionReference from "./CopyAuctionReference";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  property_id?: number | null;
  structured?: RAGResponse["structured"];
  citations?: RAGResponse["citations"];
  propertyRows?: RAGResponse["property_rows"];
  timestamp: string;
}

const GENERAL_PROMPTS = [
  "Show the latest residential auctions in Gurdaspur",
  "How do I connect a foreclosure source to Foreclosure Intelligence?",
  "What risks should I check before bidding on SARFAESI lots?",
  "Find properties below 40 Lakh reserve price",
];

const PROPERTY_PROMPTS = [
  "Is this a good deal?",
  "How is it a good deal?",
  "What should I look for & red flags?",
  "Are there people possessing the property?",
  "Are there any liens or encumbrances?",
  "What is the proper address & boundaries?",
];

function displayLotLabels(text: string): string {
  return text.replace(/\b(lot|property(?:\s+listing)?)\s*#\s*(?=\d)/gi, "$1 ");
}

export default function ChatBot() {
  const location = useLocation();
  const visibleLot = Number(matchPath("/properties/:id", location.pathname)?.params.id);
  const {
    isOpen,
    openAnalyst,
    closeAnalyst,
    activePropertyId,
    clearPropertyScope,
    consumePendingPrompt,
    pendingPrompt,
  } = useAnalyst();

  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>(() => {
    // Initial friendly greeting
    return [
      {
        id: "intro_1",
        role: "assistant",
        text: "Hello! I am your Foreclosure Research Analyst. I provide evidence-backed valuations, auction status details, comparable sales explanations, and portal onboarding guidance.",
        timestamp: "Just now",
      },
    ];
  });

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const requestId = useRef(0);
  const activeRequest = useRef<AbortController | null>(null);
  const historyStart = useRef(0);

  const submitPendingPrompt = useEffectEvent(() => {
    const prompt = consumePendingPrompt();
    if (prompt) void sendMessage(prompt);
  });

  useEffect(() => {
    if (isOpen && pendingPrompt && !loading && location.pathname !== "/login") {
      submitPendingPrompt();
    }
  }, [isOpen, pendingPrompt, loading, location.pathname]);

  useEffect(() => {
    if (!isOpen) return;
    const timer = window.setTimeout(() => inputRef.current?.focus(), 150);
    return () => window.clearTimeout(timer);
  }, [isOpen]);

  useEffect(() => {
    if (isOpen) {
      messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, loading, isOpen]);

  // Hide entirely on login page
  if (location.pathname === "/login") return null;

  async function sendMessage(textToSend: string) {
    const q = textToSend.trim();
    if (!q || loading) return;

    const currentRequest = ++requestId.current;
    const controller = new AbortController();
    activeRequest.current = controller;
    const userMsg: ChatMessage = {
      id: "u_" + Date.now(),
      role: "user",
      text: q,
      property_id: activePropertyId,
      timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    };

    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setLoading(true);

    const history = messages.slice(historyStart.current).filter((m) => !m.id.startsWith("intro_") && !m.id.startsWith("err_")).slice(-6).map((m) => ({
      role: m.role,
      text: m.text,
      property_id: m.property_id,
    }));

    try {
      const data = await askRag({
        question: q,
        property_id: activePropertyId,
        conversation_history: history,
        signal: controller.signal,
      });

      if (requestId.current !== currentRequest) return;
      const botText = data.property_rows?.length && ["batch_property_inquiry", "inventory_discovery"].includes(data.method)
        ? `${data.property_rows.length} matching properties.`
        : displayLotLabels(data.answer || data.structured?.summary || "No data was returned for this inquiry.");
      const botMsg: ChatMessage = {
        id: "a_" + Date.now(),
        role: "assistant",
        text: botText,
        property_id: data.property_ids?.length === 1 ? data.property_ids[0] : null,
        structured: data.structured,
        citations: data.citations,
        propertyRows: data.property_rows,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };

      setMessages((prev) => [...prev, botMsg]);
    } catch (err) {
      if (requestId.current !== currentRequest) return;
      if (controller.signal.aborted) return;
      console.error("Analyst Error:", err);
      const errMsg: ChatMessage = {
        id: "err_" + Date.now(),
        role: "assistant",
        text: "The analyst could not complete that request. You can try again.",
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };
      setMessages((prev) => [...prev, errMsg]);
    } finally {
      if (requestId.current === currentRequest) {
        activeRequest.current = null;
        setLoading(false);
      }
    }
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage(input);
    }
  }

  const promptSuggestions = activePropertyId ? PROPERTY_PROMPTS : GENERAL_PROMPTS;

  return (
    <>
      {/* Floating Trigger Pill (When Drawer is Closed) */}
      {!isOpen && (
        <button
          type="button"
          className="analyst-floating-trigger"
          onClick={() => openAnalyst(Number.isSafeInteger(visibleLot) && visibleLot > 0 ? visibleLot : undefined)}
          title="Open Research Analyst"
        >
          <div className="trigger-pulse-dot" />
          <span className="trigger-icon">AI</span>
          <span className="trigger-label">Research Analyst</span>
          {activePropertyId && <span className="trigger-scope-badge">Lot {activePropertyId}</span>}
        </button>
      )}

      {/* Slide-over Drawer / Docked AI Panel */}
      {isOpen && (
        <aside className="analyst-drawer" aria-label="Foreclosure Research Analyst">
          {/* Header */}
          <header className="analyst-drawer-header">
            <div className="analyst-header-info">
              <div className="analyst-title-row">
                <span className="analyst-bot-icon">AI</span>
                <span className="analyst-title">Research Analyst</span>
                <span className="analyst-live-pill">Multi-Source RAG</span>
              </div>
              <span className="analyst-subtitle">Foreclosure Due Diligence & Underwriting</span>
              {activePropertyId && (
                <div className="analyst-scope-tag">
                  <span>🎯 Scoped to Lot {activePropertyId}</span>
                  <button
                    type="button"
                    className="scope-clear-btn"
                    onClick={() => {
                      historyStart.current = messages.length;
                      clearPropertyScope();
                    }}
                    title="Remove property scope"
                  >
                    ✕ Descope
                  </button>
                </div>
              )}
            </div>

            <div className="analyst-header-actions">
              <button
                type="button"
                className="analyst-tool-btn"
                onClick={() => {
                  requestId.current += 1;
                  activeRequest.current?.abort();
                  activeRequest.current = null;
                  historyStart.current = 0;
                  consumePendingPrompt();
                  clearPropertyScope();
                  setLoading(false);
                  setMessages([
                    {
                      id: "intro_reset",
                      role: "assistant",
                      text: "Chat cleared. What property or auction market would you like to explore?",
                      timestamp: "Just now",
                    },
                  ]);
                }}
                title="Clear conversation"
              >
                Clear
              </button>
              <button
                type="button"
                className="analyst-tool-btn"
                onClick={closeAnalyst}
                title="Close Analyst Drawer"
              >
                ✕
              </button>
            </div>
          </header>

          {/* Quick Prompts Strip */}
          <div className="analyst-quick-prompts">
            {promptSuggestions.map((p, idx) => (
              <button
                key={idx}
                type="button"
                className="analyst-prompt-chip"
                onClick={() => sendMessage(p)}
                disabled={loading}
              >
                {p}
              </button>
            ))}
          </div>

          {/* Messages Stream */}
          <div className="analyst-messages-stream">
            {messages.map((m) => {
              // Extract action links
              const propertyLinks = new Set(m.propertyRows?.map((row) => `/properties/${row.property_id}`));
              const actionCitations = m.citations?.filter((c) =>
                c.kind === "action" && c.source_id && !propertyLinks.has(c.source_id)
              ) || [];

              const sources = m.citations?.filter((c) => c.kind !== "action") || [];

              return (
                <div key={m.id} className={`analyst-msg-row ${m.role}`}>
                  {m.role === "assistant" && <div className="analyst-avatar">AI</div>}

                  <div className="analyst-msg-bubble">
                    <div className="analyst-msg-text">
                      {(m.role === "assistant" ? displayLotLabels(m.text) : m.text).split("\n\n").map((para, i) => {
                        const sanitized = para
                          .replace(/\*\*(.*?)\*\*/g, "$1")
                          .replace(/[\u{1F300}-\u{1F9FF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}\u{1F1E0}-\u{1F1FF}]/gu, "")
                          .trim();

                        if (para.startsWith("### ") || para.startsWith("#### ")) {
                          return (
                            <h4 key={i} className="analyst-msg-heading">
                              {sanitized.replace(/^#+\s*/, "")}
                            </h4>
                          );
                        }
                        if (para.startsWith("- ") || para.startsWith("* ")) {
                          const items = para.split("\n").filter((l) => l.trim().length > 0);
                          return (
                            <ul key={i} className="analyst-msg-list">
                              {items.map((item, j) => {
                                const cleanItem = item
                                  .replace(/^[-*•]\s*/, "")
                                  .replace(/\*\*(.*?)\*\*/g, "$1")
                                  .replace(/[\u{1F300}-\u{1F9FF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}\u{1F1E0}-\u{1F1FF}]/gu, "")
                                  .trim();
                                return <li key={j}>{cleanItem}</li>;
                              })}
                            </ul>
                          );
                        }
                        if (para.includes("|") && para.includes("---")) {
                          const tableLines = para.split("\n").filter((l) => l.trim().startsWith("|"));
                          if (tableLines.length >= 2) {
                            const headerLine = tableLines[0];
                            const headers = headerLine
                              .split("|")
                              .slice(1, -1)
                              .map((h) => h.trim().replace(/\*\*(.*?)\*\*/g, "$1"));
                            const dataRows = tableLines.slice(2).map((r) =>
                              r
                                .split("|")
                                .slice(1, -1)
                                .map((c) => c.trim().replace(/\*\*(.*?)\*\*/g, "$1"))
                            );
                            return (
                              <div
                                key={i}
                                className="analyst-table-scroll"
                                style={{
                                  overflowX: "auto",
                                  margin: "10px 0",
                                  borderRadius: "6px",
                                  border: "1px solid var(--border-subtle, rgba(255,255,255,0.1))",
                                }}
                              >
                                <table
                                  style={{
                                    width: "100%",
                                    borderCollapse: "collapse",
                                    fontSize: "11px",
                                    textAlign: "left",
                                  }}
                                >
                                  <thead>
                                    <tr
                                      style={{
                                        background: "rgba(255,255,255,0.06)",
                                        borderBottom: "1px solid var(--border-subtle, rgba(255,255,255,0.15))",
                                      }}
                                    >
                                      {headers.map((h, hi) => (
                                        <th
                                          key={hi}
                                          style={{
                                            padding: "6px 8px",
                                            fontWeight: 600,
                                            whiteSpace: "nowrap",
                                          }}
                                        >
                                          {h}
                                        </th>
                                      ))}
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {dataRows.map((row, ri) => (
                                      <tr
                                        key={ri}
                                        style={{
                                          borderBottom: "1px solid rgba(255,255,255,0.04)",
                                        }}
                                      >
                                        {row.map((cell, ci) => (
                                          <td
                                            key={ci}
                                            style={{
                                              padding: "6px 8px",
                                              whiteSpace: ci === 0 ? "nowrap" : "normal",
                                            }}
                                          >
                                            {cell}
                                          </td>
                                        ))}
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              </div>
                            );
                          }
                        }
                        return <p key={i}>{sanitized}</p>;
                      })}

                      {/* Structured Analysis Notes */}
                      {m.structured && (
                        <details className="analyst-note-box">
                          <summary>Analysis details</summary>
                          <div className="analyst-structured-grid">
                          {m.structured.strengths && m.structured.strengths.length > 0 && (
                            <div className="analyst-note-box positive">
                              <strong>Supporting Evidence:</strong>
                              <ul>
                                {m.structured.strengths.map((s, idx) => (
                                  <li key={idx}>
                                    {s
                                      .replace(/^[-*•+]\s*/, "")
                                      .replace(/\*\*(.*?)\*\*/g, "$1")
                                      .replace(/[\u{1F300}-\u{1F9FF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}\u{1F1E0}-\u{1F1FF}]/gu, "")}
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )}

                          {m.structured.risks && m.structured.risks.length > 0 && (
                            <div className="analyst-note-box negative">
                              <strong>Identified Risks:</strong>
                              <ul>
                                {m.structured.risks.map((r, idx) => (
                                  <li key={idx}>
                                    {r
                                      .replace(/^[-*•+]\s*/, "")
                                      .replace(/\*\*(.*?)\*\*/g, "$1")
                                      .replace(/[\u{1F300}-\u{1F9FF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}\u{1F1E0}-\u{1F1FF}]/gu, "")}
                                  </li>
                                ))}
                              </ul>
                            </div>
                          )}

                          {m.structured.recommendation && (
                            <div className="analyst-note-box recommendation">
                              <strong>Bottom Line:</strong> {m.structured.recommendation.replace(/\*\*(.*?)\*\*/g, "$1")}
                            </div>
                          )}
                          </div>
                        </details>
                      )}

                      {Boolean(m.propertyRows?.length) && (
                        <div className="analyst-table-scroll">
                          <table className="auction-results-table">
                            <thead><tr>
                              <th scope="col">Property</th><th scope="col">Auction date</th>
                              <th scope="col">Reserve price</th><th scope="col">Area</th><th scope="col">Details</th>
                            </tr></thead>
                            <tbody>{m.propertyRows?.map((row) => (
                              <tr key={row.property_id}>
                                <td><strong>Lot {row.property_id}</strong><br />{row.address}</td>
                                <td>{formatAuctionDate(row.auction_date)}</td>
                                <td>{formatINR(row.reserve_price)}</td>
                                <td>{row.area_label ?? (row.area_sqft == null ? "Not recorded" : `${row.area_sqft.toLocaleString("en-IN")} sq ft`)}</td>
                                <td><Link className="analyst-action-pill" aria-label={`Open property, Lot ${row.property_id}`} to={`/properties/${row.property_id}`}>Open property</Link></td>
                              </tr>
                            ))}</tbody>
                          </table>
                        </div>
                      )}

                      {sources.length > 0 && (
                        <details className="analyst-note-box">
                          <summary>Sources ({sources.length})</summary>
                          <ol className="analyst-msg-list">
                            {sources.map((source, index) => (
                              <li key={index}>
                                <strong>{source.title || "Source record"}</strong>
                                {source.page_number != null && ` (page ${source.page_number})`}
                                <p>{source.excerpt}</p>
                              </li>
                            ))}
                          </ol>
                        </details>
                      )}

                      {/* Action Links Buttons */}
                      {(actionCitations.length > 0 || (m.property_id && m.role === "assistant")) && (
                        <div className="analyst-action-bar">
                          {m.property_id && m.role === "assistant" && (
                            <button
                              type="button"
                              className="analyst-action-pill"
                              style={{ cursor: "pointer", background: "none", border: "1px solid var(--border-color, #dbdbdb)", fontWeight: 500 }}
                              onClick={() => sendMessage(`Provide a full deep investment and risk analysis for Lot ${m.property_id}`)}
                            >
                              Deep Analysis →
                            </button>
                          )}
                          {actionCitations.map((act, idx) => {
                            const targetUrl = act.source_id || "/dashboard";
                            const isDocumentFile = targetUrl.startsWith("/documents/") || targetUrl.includes("/file");
                            const isExternal = targetUrl.startsWith("http");

                            if (isExternal || isDocumentFile) {
                              const backendBase = (api.defaults.baseURL ?? "/api").replace(/\/+$/, "");
                              const href = isExternal
                                ? targetUrl
                                : `${backendBase}${targetUrl}`;
                              return (
                                <span key={idx} className="auction-portal-reference">
                                <a href={href}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="analyst-action-pill"
                                >
                                  {act.title} ↗
                                </a>
                                {act.reference_label && act.reference_value && (
                                  <CopyAuctionReference label={act.reference_label} value={act.reference_value} />
                                )}
                                </span>
                              );
                            }

                            return (
                              <Link
                                key={idx}
                                to={targetUrl}
                                className="analyst-action-pill"
                              >
                                {act.title} →
                              </Link>
                            );
                          })}
                        </div>
                      )}
                    </div>

                    <span className="analyst-timestamp">{m.timestamp}</span>
                  </div>
                </div>
              );
            })}

            {loading && (
              <div className="analyst-msg-row assistant">
                <div className="analyst-avatar">AI</div>
                <div className="analyst-msg-bubble loading">
                  <div className="analyst-typing-dots">
                    <span></span>
                    <span></span>
                    <span></span>
                  </div>
                </div>
              </div>
            )}

            <div ref={messagesEndRef} />
          </div>

          {/* Bottom Dock Input Bar */}
          <footer className="analyst-dock-input">
            <form
              className="analyst-input-form"
              onSubmit={(e) => {
                e.preventDefault();
                sendMessage(input);
              }}
            >
              <input
                ref={inputRef}
                type="text"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={
                  activePropertyId
                    ? `Ask about Lot ${activePropertyId} (valuation, EMD, notice, comparables)...`
                    : "Ask about auctions, reserve prices, locations, or source setup..."
                }
                disabled={loading}
              />
              {loading ? (
                <button type="button" className="analyst-send-btn" title="Stop response" onClick={() => {
                  requestId.current += 1;
                  activeRequest.current?.abort();
                  activeRequest.current = null;
                  setLoading(false);
                }}>
                  Stop
                </button>
              ) : (
                <button
                  type="submit"
                  className="analyst-send-btn"
                  disabled={loading || !input.trim()}
                  title="Send to Research Analyst"
                >
                  ↑
                </button>
              )}
            </form>
          </footer>
        </aside>
      )}
    </>
  );
}
