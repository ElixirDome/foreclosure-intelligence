import '@testing-library/jest-dom/vitest';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ChatBot from './ChatBot';
import { AnalystProvider, useAnalyst } from '../context/AnalystContext';
import * as ragApi from '../api/rag';

// Mock api client
vi.mock('../api/client', () => {
  return {
    default: {
      defaults: {
        baseURL: 'http://localhost:8000',
      },
      get: vi.fn(),
      post: vi.fn(),
    },
  };
});

describe('ChatBot Component', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  const renderChatBot = (path = "/") => {
    return render(
      <MemoryRouter initialEntries={[path]}>
        <AnalystProvider>
          <ChatBot />
        </AnalystProvider>
      </MemoryRouter>
    );
  };

  it('renders closed toggle bubble initially', () => {
    renderChatBot();
    const launcher = screen.getByTitle(/Open Research Analyst/i);
    expect(launcher).toBeInTheDocument();
  });

  it('opens panel when toggle button is clicked', () => {
    renderChatBot();
    const launcher = screen.getByTitle(/Open Research Analyst/i);
    fireEvent.click(launcher);

    expect(screen.getByLabelText(/Foreclosure Research Analyst/i)).toBeInTheDocument();
    expect(screen.getByText(/evidence-backed valuations/i)).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/Ask about auctions/i)).toBeInTheDocument();
  });

  it('sends the visible lot with a contextual purchase request', async () => {
    const ask = vi.spyOn(ragApi, 'askRag').mockResolvedValueOnce({
      question: 'i want to buy this',
      answer: 'The published bidding window for Lot 1662 has closed.',
      citations: [{ kind: 'action', title: 'View auction notice', source_id: '/documents/2151/file', excerpt: '', score: 1 }],
      context_kinds: ['analyst', 'auction_participation'],
      property_ids: [1662], document_ids: [], chunks_used: 0,
      method: 'auction_participation', mode: 'hybrid',
    });
    renderChatBot('/properties/1662');
    fireEvent.click(screen.getByTitle(/Open Research Analyst/i));
    fireEvent.change(screen.getByPlaceholderText(/Ask about Lot 1662/i), { target: { value: 'i want to buy this' } });
    fireEvent.click(screen.getByTitle(/Send to Research Analyst/i));
    expect(ask).toHaveBeenCalledWith(expect.objectContaining({ question: 'i want to buy this', property_id: 1662 }));
    expect(await screen.findByRole('link', { name: /View auction notice/i })).toHaveAttribute('href', 'http://localhost:8000/documents/2151/file');
  });

  it('renders external and document action pills as real anchor links with target _blank', async () => {
    // Spy on askRag to return citations with action links
    vi.spyOn(ragApi, 'askRag').mockResolvedValueOnce({
      question: 'Show document notice',
      answer: 'Here is the auction notice and property details.',
      citations: [
        {
          title: 'Auction Notice PDF',
          source_id: '/documents/999/file',
          kind: 'action',
          excerpt: 'Auction notice',
          score: 1.0,
        },
        {
          title: 'PNB Bank Portal',
          source_id: 'https://pnbindia.in/sarfaesi',
          kind: 'action',
          excerpt: 'Bank portal',
          score: 1.0,
        },
        {
          title: 'View Property Record',
          source_id: '/properties/101',
          kind: 'action',
          excerpt: 'Property details',
          score: 1.0,
        },
      ],
      context_kinds: ['document'],
      property_ids: [101],
      document_ids: [999],
      chunks_used: 1,
      method: 'rag',
      mode: 'targeted',
    });

    renderChatBot();
    // Open chat
    fireEvent.click(screen.getByTitle(/Open Research Analyst/i));

    const input = screen.getByPlaceholderText(/Ask about auctions/i);
    fireEvent.change(input, { target: { value: 'Show document notice' } });

    const sendBtn = screen.getByTitle(/Send to Research Analyst/i);
    fireEvent.click(sendBtn);

    // Wait for the response to render
    await waitFor(() => {
      expect(screen.getByText(/Here is the auction notice/i)).toBeInTheDocument();
    });

    // 1. Document file link should be an <a> tag pointing to full backend baseURL + /documents/999/file
    const docLink = screen.getByRole('link', { name: /Auction Notice PDF ↗/i });
    expect(docLink).toBeInTheDocument();
    expect(docLink).toHaveAttribute('href', 'http://localhost:8000/documents/999/file');
    expect(docLink).toHaveAttribute('target', '_blank');
    expect(docLink).toHaveAttribute('rel', 'noopener noreferrer');

    // 2. External bank portal link should be an <a> tag with external target
    const extLink = screen.getByRole('link', { name: /PNB Bank Portal ↗/i });
    expect(extLink).toBeInTheDocument();
    expect(extLink).toHaveAttribute('href', 'https://pnbindia.in/sarfaesi');
    expect(extLink).toHaveAttribute('target', '_blank');

    // 3. Internal property link should be a React Router Link pointing to /properties/101
    const internalLink = screen.getByRole('link', { name: /View Property Record →/i });
    expect(internalLink).toBeInTheDocument();
    expect(internalLink).toHaveAttribute('href', '/properties/101');
    expect(internalLink).not.toHaveAttribute('target');
  });

  it("sends a newly queued property question while the panel is already open", async () => {
    function PropertyAction() {
      const { openAnalyst } = useAnalyst();
      return <button onClick={() => openAnalyst(42, "Auction property", "What is the EMD deadline?")}>
        Ask about lot 42
      </button>;
    }

    const ask = vi.spyOn(ragApi, "askRag").mockResolvedValueOnce({
      question: "What is the EMD deadline?",
      answer: "EMD deadline: Not recorded",
      citations: [{
        kind: "property",
        title: "Property Listing #42",
        excerpt: "EMD deadline: Not recorded",
        score: 1,
        property_id: 42,
      }],
      context_kinds: ["analyst", "status_inquiry"],
      property_ids: [42],
      document_ids: [],
      chunks_used: 0,
      method: "status_inquiry",
      mode: "hybrid",
    });
    render(
      <MemoryRouter>
        <AnalystProvider>
          <PropertyAction />
          <ChatBot />
        </AnalystProvider>
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByTitle(/Open Research Analyst/i));
    fireEvent.click(screen.getByRole("button", { name: "Ask about lot 42" }));

    await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
    expect(ask).toHaveBeenCalledWith(expect.objectContaining({
      question: "What is the EMD deadline?",
      property_id: 42,
    }));
    await screen.findByText("Sources (1)");
    expect(screen.getByText("Property Listing #42")).toBeInTheDocument();
  });

  it('can be closed via close button', () => {
    renderChatBot();
    // Open
    fireEvent.click(screen.getByTitle(/Open Research Analyst/i));
    expect(screen.getByLabelText(/Foreclosure Research Analyst/i)).toBeInTheDocument();

    // Close
    const closeBtn = screen.getByTitle(/Close Analyst Drawer/i);
    fireEvent.click(closeBtn);

    // Should return to toggle button
    expect(screen.getByTitle(/Open Research Analyst/i)).toBeInTheDocument();
  });
});
