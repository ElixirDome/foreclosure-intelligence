import { sourceDocumentUrl } from "../api/propertyFormat";
import type { Property } from "../api/types";
import CopyAuctionReference from "./CopyAuctionReference";

export default function PropertySourceLinks({ property }: { property: Property }) {
  const listing = property.source_listing_url;
  const portal = property.source_search_url;
  const notice = sourceDocumentUrl(property.source_notice_url);
  const ref = property.property_unique_id || (property.auction_id?.startsWith("pnb:") ? null : property.auction_id);

  return (
    <>
      {listing ? (
        <a className="dashboard-source-button" href={listing} target="_blank" rel="noopener noreferrer">View original listing</a>
      ) : portal ? (
        <>
          <a className="dashboard-source-button" href={portal} target="_blank" rel="noopener noreferrer">Search auction portal</a>
          {ref && <CopyAuctionReference label={property.property_unique_id ? "Bank Property ID" : "Auction ID"} value={ref} />}
        </>
      ) : <span className="muted">Official listing unavailable</span>}
      {notice && <a className="dashboard-source-button secondary" href={notice} target="_blank" rel="noopener noreferrer">View notice PDF</a>}
    </>
  );
}
