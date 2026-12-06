import { useEffect, useMemo, useState } from "react";
import { Circle, CircleMarker, MapContainer, Pane, Popup, useMap } from "react-leaflet";
import L from "leaflet";
import type { HeatPoint, Organization } from "../types/platform";
import MapTiles from "./map/MapTiles";
import { areaPathOptions, basePathOptions } from "./map/mapStyle";

type Layer = "all" | "waiting" | "rescued" | "critical";

// One hue per layer: a heat map shows "how many here", so light to dark of a single colour.
const LAYERS: { key: Layer; label: string; color: string; hint: string }[] = [
  { key: "all", label: "All reports", color: "#D9692F", hint: "Every report in your area, rescued or not." },
  { key: "waiting", label: "Still waiting", color: "#E5534B", hint: "Animals no team has rescued yet." },
  { key: "rescued", label: "Rescued", color: "#16946A", hint: "Where your team has already rescued animals." },
  { key: "critical", label: "Critical", color: "#B42318", hint: "Waiting animals marked critical or high." },
];

const pick = (layer: Layer, point: HeatPoint) =>
  layer === "all" ||
  point.group === layer ||
  (layer === "critical" && point.group === "waiting" && (point.severity === "critical" || point.severity === "high"));

function hasBase(organization?: Organization | null): organization is Organization {
  return Boolean(organization && Number.isFinite(organization.latitude) && Number.isFinite(organization.longitude));
}

/** Frame the team's service area (or the points, if it has none). */
function Frame({ points, organization }: { points: HeatPoint[]; organization?: Organization | null }) {
  const map = useMap();
  const key = `${points.length}:${organization?.id ?? ""}`;
  useEffect(() => {
    const bounds = L.latLngBounds([]);
    if (hasBase(organization) && organization.radius) {
      bounds.extend(L.latLng(organization.latitude, organization.longitude).toBounds(organization.radius * 1600));
    } else {
      points.forEach((point) => bounds.extend([point.lat, point.lng]));
    }
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [24, 24], maxZoom: 14 });
    // key captures what the bounds depend on.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [map, key]);
  return null;
}

/**
 * Where strays are reported most. Each point is a soft circle in a blurred pane, so where
 * several overlap the colour builds up into a hot spot. No heat-map library needed.
 */
function HeatMap({ points, organization }: { points: HeatPoint[]; organization?: Organization | null }) {
  const [layer, setLayer] = useState<Layer>("all");
  const active = LAYERS.find((item) => item.key === layer) ?? LAYERS[0];
  const shown = useMemo(() => points.filter((point) => pick(layer, point)), [points, layer]);

  return (
    <div className="heat-map">
      <div className="tabs heat-tabs" role="tablist" aria-label="What the heat map shows">
        {LAYERS.map((item) => {
          const count = points.filter((point) => pick(item.key, point)).length;
          return (
            <button key={item.key} type="button" role="tab" className="tab" aria-selected={layer === item.key} onClick={() => setLayer(item.key)}>
              <span className="heat-tab-dot" style={{ background: item.color }} aria-hidden="true" />
              {item.label} <span className="heat-tab-count">{count}</span>
            </button>
          );
        })}
      </div>
      <div className="location-map-shell">
        <MapContainer center={[33.68, 73.05]} zoom={11} scrollWheelZoom={false} className="location-map heat-map-canvas">
          <MapTiles />
          <Frame points={points} organization={organization} />
          {hasBase(organization) && organization.radius ? (
            <Circle center={[organization.latitude, organization.longitude]} radius={organization.radius * 1000} pathOptions={{ ...areaPathOptions, fillOpacity: 0.03 }} />
          ) : null}
          <Pane name="heat" className="heat-pane">
            {shown.map((point, index) => (
              <Circle
                key={`${layer}-${index}`}
                center={[point.lat, point.lng]}
                radius={700}
                pathOptions={{ stroke: false, fillColor: active.color, fillOpacity: 0.38 }}
              />
            ))}
          </Pane>
          {hasBase(organization) ? (
            <CircleMarker center={[organization.latitude, organization.longitude]} radius={7} pathOptions={basePathOptions()}>
              <Popup>Your base: {organization.name}</Popup>
            </CircleMarker>
          ) : null}
        </MapContainer>
      </div>
      <div className="heat-legend">
        <span>Fewer</span>
        <span className="heat-legend-ramp" style={{ background: `linear-gradient(90deg, ${active.color}14, ${active.color})` }} aria-hidden="true" />
        <span>More reports</span>
        <span className="heat-legend-hint">{active.hint}</span>
      </div>
    </div>
  );
}

export default HeatMap;
