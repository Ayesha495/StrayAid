import { Link } from "react-router-dom";
import { ArrowRight, Clock, HeartHandshake, Home, MapPinned, PawPrint, Siren } from "lucide-react";
import type { AreaSeverity, DashboardData, RescueStory, Severity } from "../types/platform";
import { SEVERITIES, SEVERITY_COLORS } from "./map/mapStyle";

const hours = (value: number | null | undefined) => (value == null ? "—" : value < 1 ? `${Math.round(value * 60)} min` : `${value.toFixed(1)} h`);

/** The team's impact as big numbers: what it has done, what is waiting, how fast it answers. */
export function ImpactStrip({ impact }: { impact: NonNullable<DashboardData["impact"]> }) {
  const tiles = [
    { tone: "green", icon: <PawPrint size={18} />, value: impact.rescued, label: "Animals rescued", note: `of ${impact.accepted} cases accepted` },
    { tone: "purple", icon: <Home size={18} />, value: impact.homes_found, label: "Found a home", note: "adopted into families" },
    { tone: "coral", icon: <Siren size={18} />, value: impact.waiting, label: "Waiting near you", note: "not rescued yet" },
    { tone: "blue", icon: <Clock size={18} />, value: hours(impact.median_response_hours), label: "To accept a report", note: "median response time" },
    { tone: "amber", icon: <MapPinned size={18} />, value: impact.areas_covered, label: "Neighbourhoods", note: "your team has worked in" },
  ];
  return (
    <dl className="impact-strip" aria-label="Your impact">
      {tiles.map((tile) => (
        <div key={tile.label} className={`impact-tile impact-${tile.tone}`}>
          <dt>
            <span className="impact-icon" aria-hidden="true">{tile.icon}</span>
            {tile.label}
          </dt>
          <dd>
            <strong>{tile.value}</strong>
            <small>{tile.note}</small>
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** Waiting animals split by severity: a segmented bar with every part named and counted. */
export function SeverityBar({ counts }: { counts: Record<Severity, number> }) {
  const total = SEVERITIES.reduce((sum, item) => sum + counts[item.key], 0);
  if (!total) return null;
  return (
    <div className="severity-bar-wrap">
      <div className="severity-bar" role="img" aria-label={SEVERITIES.map((item) => `${counts[item.key]} ${item.label.toLowerCase()}`).join(", ")}>
        {SEVERITIES.filter((item) => counts[item.key]).map((item) => (
          <span key={item.key} style={{ flexGrow: counts[item.key], background: SEVERITY_COLORS[item.key] }} title={`${counts[item.key]} ${item.label.toLowerCase()}`} />
        ))}
      </div>
      <ul className="severity-key">
        {SEVERITIES.map((item) => (
          <li key={item.key}>
            <i style={{ background: SEVERITY_COLORS[item.key] }} aria-hidden="true" />
            {item.label} <b>{counts[item.key]}</b>
          </li>
        ))}
      </ul>
    </div>
  );
}

const MAX_PAWS = 10;

/** One paw per animal still waiting in each area, coloured by how urgent it is. */
export function AreaPaws({ areas }: { areas: AreaSeverity[] }) {
  if (!areas.length) return <p className="empty-state">No reports with a neighbourhood yet.</p>;
  return (
    <>
      <ul className="area-paws">
        {areas.map((row) => {
          const paws = SEVERITIES.flatMap((item) => Array.from({ length: row.waiting[item.key] }, () => item));
          const waiting = paws.length;
          return (
            <li key={row.area}>
              <span className="area-name">{row.area}</span>
              <span className="area-paw-row" aria-hidden="true">
                {paws.slice(0, MAX_PAWS).map((item, index) => (
                  <PawPrint key={index} size={16} fill={SEVERITY_COLORS[item.key]} color={SEVERITY_COLORS[item.key]} strokeWidth={1.5}>
                    <title>{`${item.label} · ${row.area}`}</title>
                  </PawPrint>
                ))}
                {waiting > MAX_PAWS ? <em>+{waiting - MAX_PAWS}</em> : null}
                {!waiting ? <em className="area-clear">All clear</em> : null}
              </span>
              <span className="area-counts">
                <b>{waiting}</b> waiting · <span className="area-rescued">{row.rescued} rescued</span>
              </span>
              <span className="sr-only">
                {SEVERITIES.filter((item) => row.waiting[item.key]).map((item) => `${row.waiting[item.key]} ${item.label.toLowerCase()}`).join(", ")}
              </span>
            </li>
          );
        })}
      </ul>
      <ul className="severity-key area-key" aria-label="Paw colours">
        {SEVERITIES.map((item) => (
          <li key={item.key}>
            <PawPrint size={13} fill={SEVERITY_COLORS[item.key]} color={SEVERITY_COLORS[item.key]} aria-hidden="true" />
            {item.label}
          </li>
        ))}
      </ul>
    </>
  );
}

const day = (value: string) => new Date(value).toLocaleDateString(undefined, { day: "numeric", month: "short" });

/** Animals the team rescued that now have families: the "happy endings". */
export function RescueStories({ stories }: { stories: RescueStory[] }) {
  if (!stories.length) {
    return <p className="empty-state">When an animal you rescued is adopted, its story shows up here.</p>;
  }
  return (
    <ul className="rescue-stories">
      {stories.map((story) => (
        <li key={story.id}>
          <Link to={`/animals/${story.id}`} className="story-link">
            <span className="story-photo">
              {story.image ? <img src={story.image} alt={`${story.name} the ${story.species.toLowerCase()}`} loading="lazy" /> : null}
              <span className="story-badge"><HeartHandshake size={13} aria-hidden="true" /> Home in {story.days_to_home} days</span>
            </span>
            <span className="story-name">{story.name}</span>
            <span className="story-path">
              Found {story.area ? `at ${story.area}` : ""} {day(story.found_on)} <ArrowRight size={12} aria-hidden="true" /> home {day(story.home_on)}
            </span>
            <span className="story-text">{story.story}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}
