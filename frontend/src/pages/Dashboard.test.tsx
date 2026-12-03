import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import api from "../api/client";
import { AnalystProvider } from "../context/AnalystContext";
import Dashboard from "./Dashboard";
import PropertySourceLinks from "../components/PropertySourceLinks";
import { propertyTitle } from "../api/propertyFormat";
import type { Property } from "../api/types";

vi.mock("../api/client", () => ({
  default: { defaults: { baseURL: "http://localhost:8000" }, get: vi.fn() },
}));

it("renders distinct source actions and copies the reference for portal search", async () => {
  const property = {
    address: "ALL that the Commercial Space measuring " + "a long legal description ".repeat(30),
  } as Property;
  expect(propertyTitle(property)).toBe("Commercial Space");
  const { rerender } = render(<PropertySourceLinks property={{
    ...property, source_listing_url: "https://baanknet.com/property-detail/294480/checked",
  }} />);
  expect(screen.getByRole("link", { name: "View original listing" })).toHaveAttribute(
    "href", "https://baanknet.com/property-detail/294480/checked",
  );
  rerender(<PropertySourceLinks property={{ ...property, source_notice_url: "/documents/1/file" }} />);
  expect(screen.getByRole("link", { name: "View notice PDF" })).toHaveAttribute("href", "http://localhost:8000/documents/1/file");
  expect(screen.getByText("Official listing unavailable")).toBeInTheDocument();
  rerender(<PropertySourceLinks property={{
    ...property, source_search_url: "https://baanknet.com/property-listing",
    source_notice_url: "/documents/1/file", property_unique_id: "CNRB108468179A",
  }} />);
  expect(screen.getByRole("link", { name: "Search auction portal" })).toHaveAttribute("href", "https://baanknet.com/property-listing");
  expect(screen.getByRole("link", { name: "View notice PDF" })).toBeInTheDocument();
  const clipboard = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  try {
    fireEvent.click(screen.getByRole("button", { name: "Copy Bank Property ID CNRB108468179A" }));
    expect(await screen.findByText("Copied")).toBeInTheDocument();
    expect(clipboard).toHaveBeenCalledWith("CNRB108468179A");
  } finally {
    vi.unstubAllGlobals();
  }
  rerender(<PropertySourceLinks property={property} />);
  expect(screen.getByText("Official listing unavailable")).toBeInTheDocument();
});

it("opens the server-filtered photo inventory from a dashboard button", async () => {
  const get = vi.mocked(api.get);
  get.mockImplementation(async (path) => {
    if (path === "/auth/me/preferences") return { data: { onboarding_completed: true } };
    if (path === "/properties/summary") return {
      data: { total_properties: 7, upcoming_auctions: 0, residential: 0, commercial: 0, sold: 0, with_photos: 7 },
    };
    return { data: { items: [], page: 1, limit: 20, total: 0, pages: 0 } };
  });

  render(
    <MemoryRouter>
      <AnalystProvider><Dashboard /></AnalystProvider>
    </MemoryRouter>,
  );

  expect(screen.getByRole("searchbox", { name: "Find a property" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /open auctions/i })).toHaveAttribute("aria-pressed", "true");

  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "2237" } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  await waitFor(() => expect(get).toHaveBeenCalledWith("/properties/", expect.objectContaining({
    params: expect.objectContaining({ page: 1, inventory: "all", search: "2237", sort_by: "price", order: "asc" }),
  })));
  fireEvent.change(screen.getByRole("combobox", { name: "Sort by reserve price" }), { target: { value: "desc" } });
  await waitFor(() => expect(get).toHaveBeenCalledWith("/properties/", expect.objectContaining({
    params: expect.objectContaining({ sort_by: "price", order: "desc" }),
  })));

  fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
  const photos = await screen.findByRole("button", { name: /with photos, 7/i });
  fireEvent.click(photos);

  expect(photos).toHaveAttribute("aria-pressed", "true");
  await waitFor(() => expect(get).toHaveBeenCalledWith("/properties/", expect.objectContaining({
    params: expect.objectContaining({ page: 1, inventory: "all", with_photos: true }),
  })));
});

it("opens the legacy Sold view as Past Auctions with Sold selected", async () => {
  const get = vi.mocked(api.get);
  get.mockResolvedValue({ data: { items: [], page: 1, total: 0, pages: 0 } });
  render(
    <MemoryRouter initialEntries={["/dashboard?tab=sold"]}>
      <AnalystProvider><Dashboard /></AnalystProvider>
    </MemoryRouter>,
  );
  expect(screen.getByRole("button", { name: /past auctions/i })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "Sold" })).toHaveAttribute("aria-pressed", "true");
  await waitFor(() => expect(get).toHaveBeenCalledWith("/properties/", expect.objectContaining({
    params: expect.objectContaining({ page: 1, inventory: "past", round_filter: "sold" }),
  })));
});

it("applies dashboard filters before pagination, retains them on live refresh, and clears them", async () => {
  const get = vi.mocked(api.get);
  get.mockClear();
  get.mockImplementation(async (path, config) => {
    const params = config?.params as { city?: string; page?: number } | undefined;
    if (path === "/auth/me/preferences") return { data: { onboarding_completed: true } };
    if (path === "/properties/locations") {
      return { data: params?.city ? { localities: ["Pirojpur"] } : { cities: ["Malda"] } };
    }
    return { data: { items: [], page: params?.page ?? 1, limit: 20, total: 21, pages: 2 } };
  });
  const stream = new EventTarget();
  vi.stubGlobal("EventSource", class {
    addEventListener = stream.addEventListener.bind(stream);
    close() {}
  });
  localStorage.setItem("access_token", "test-token");

  try {
    render(<MemoryRouter><AnalystProvider><Dashboard /></AnalystProvider></MemoryRouter>);
    await screen.findByRole("option", { name: "Malda" });
    fireEvent.change(screen.getByRole("combobox", { name: "City" }), { target: { value: "Malda" } });
    await waitFor(() => expect(document.querySelector("#dashboard-localities option")).toHaveValue("Pirojpur"));
    fireEvent.change(screen.getByLabelText("Locality / Neighborhood"), { target: { value: "Pirojpur" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "Minimum" }), { target: { value: "700" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "Maximum" }), { target: { value: "900" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Date Added" }), { target: { value: "7" } });
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "Pirojpur Dwijendra" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply Filters" }));

    const filters = { city: "Malda", locality: "Pirojpur", min_area: 700, max_area: 900, date_added: "7" };
    const currentParams = () => get.mock.calls.filter(([path]) => path === "/properties/").at(-1)?.[1]?.params;
    const combined = { inventory: "open", search: "Pirojpur Dwijendra", ...filters };
    await waitFor(() => expect(currentParams()).toMatchObject({ ...combined, page: 1 }));
    expect(currentParams()).not.toHaveProperty("property_type");
    fireEvent.click(await screen.findByRole("button", { name: /Next/ }));
    await screen.findByRole("button", { name: /Previous/ });
    expect(currentParams()).toMatchObject({ ...combined, page: 2 });

    get.mockClear();
    await act(async () => { stream.dispatchEvent(new Event("property_updated")); });
    expect(currentParams()).toMatchObject({ ...combined, page: 2 });

    fireEvent.click(screen.getByRole("button", { name: "Clear Filters" }));
    await waitFor(() => expect(currentParams()).toEqual({
      page: 1, limit: 20, sort_by: "price", order: "asc", inventory: "open", search: "Pirojpur Dwijendra",
    }));
    expect(screen.getByRole("combobox", { name: "City" })).toHaveValue("");
    expect(screen.getByLabelText("Locality / Neighborhood")).toHaveValue("");
    expect(screen.getByRole("spinbutton", { name: "Minimum" })).toHaveValue(null);
    expect(screen.getByRole("spinbutton", { name: "Maximum" })).toHaveValue(null);
    expect(screen.getByRole("combobox", { name: "Date Added" })).toHaveValue("");
  } finally {
    localStorage.removeItem("access_token");
    vi.unstubAllGlobals();
  }
});
