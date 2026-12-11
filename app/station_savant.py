"""
Station Savant: one page per station, picked with ?station=<station_id>.

Run from the project folder:
    .\\.venv\\Scripts\\python.exe -m streamlit run app\\station_savant.py

Each page section is a render_* function; main() decides the layout.
Fonts come from .streamlit\\config.toml ([theme] font = Roboto Condensed).
"""

import html
import math
from datetime import timedelta
from pathlib import Path

import altair as alt
import keyring
import pandas as pd
import pydeck as pdk
import streamlit as st
from dateutil.relativedelta import relativedelta

import queries as q


# Categorical slots 1-2 (blue, orange), stepped separately for each theme.
SERIES_COLORS = {
    "light": ["#257de0", "#f47230"],
    "dark": ["#338ced", "#e76624"],
}

# Chart text font. The page already loads it via [theme] font in
# .streamlit\config.toml; this makes Altair axes, legends and tooltips use it.
CHART_FONT = "'Roboto Condensed', 'Arial Narrow', sans-serif"

# Percentile slider colors: (percentile, bar color, dot color) stops,
# blue (low) -> red (high), blended in between. The dot is a slightly
# darker shade of the bar. Below the 1st or above the 99th, the end colors
# are used. Same stops in light and dark themes.
PERCENTILE_STOPS = [
    (1, "#3661AD", "#325AA1"),
    (25, "#7A96C0", "#728CB3"),
    (50, "#B4CFD1", "#A8C1C3"),
    (75, "#D58779", "#C67E71"),
    (99, "#D82129", "#C91F26"),
]

# Slider track (thin line), reference lines, and page background (the ring
# around each dot), per theme.
PERCENTILE_COLORS = {
    "light": {"track": "#efefef", "tick": "#d4d4d4", "surface": "#ffffff"},
    "dark": {"track": "#2e2e2e", "tick": "#4a4a4a", "surface": "#0e1117"},
}

# Light grey vertical reference lines on every slider, at these percentiles.
PERCENTILE_TICKS = [1, 50, 99]

# Slider rows, in groups (a gap is drawn between groups). Each row is
# (label, value column, percentile column in `station_percentiles`,
# value kind). Kind "per_day" shows '12.3/day'; "share" shows '34%'.
PERCENTILE_GROUPS = [
    [("Total activity", "avg_total_activity", "pct_total_activity",
      "per_day")],
    [("Arrivals", "avg_arrivals", "pct_arrivals", "per_day"),
     ("Departures", "avg_departures", "pct_departures", "per_day")],
    [("Weekday %", "weekday_share", "pct_weekday_share", "share"),
     ("Weekday arrivals", "avg_weekday_arrivals", "pct_weekday_arrivals",
      "per_day"),
     ("Weekday departures", "avg_weekday_departures",
      "pct_weekday_departures", "per_day"),
     ("Rush hour %", "rush_share", "pct_rush_share", "share")],
    [("Weekend arrivals", "avg_weekend_arrivals", "pct_weekend_arrivals",
      "per_day"),
     ("Weekend departures", "avg_weekend_departures",
      "pct_weekend_departures", "per_day")],
]

# Keep in step with MIN_RANKED_DAYS in build_app_tables.py.
MIN_RANKED_DAYS = 30

# Period the percentiles cover, for labels. Keep in step with
# PERCENTILE_START / PERCENTILE_END in build_app_tables.py.
PERCENTILE_PERIOD = "2026"

# Rush hour, for labels. Keep in step with the hours in q.yearly_stats()
# and RUSH_HOURS in build_app_tables.py.
RUSH_HOUR_LABEL = "7–9am or 4–6pm"

# Logo at the top left: app\assets\divvy_savant_logo_underconst.png, next to
# this script. Shown LOGO_WIDTH pixels wide; skipped if the file is missing.
LOGO_PATH = Path(__file__).parent / "assets" / "divvy_savant_logo_underconst.png"
LOGO_WIDTH = 320

FAVICON_PATH = Path(__file__).parent / "assets" / "divvy_savant_favicon.png"

# Left card: a fixed (not draggable or zoomable) map of the station's
# location, above the station name.
LOCATION_MAP_HEIGHT = 200
LOCATION_MAP_ZOOM = 15
LOCATION_DOT_PX = 7

# Right card: map of where the most recent trips from this station went
# (ended) or came from (started). Clicking the last word of the title
# switches between the two.
RECENT_TRIPS = 250
TRIP_MAP_HEIGHT = 380
TRIP_MAP_MAX_ZOOM = 15
TRIP_MAP_MIN_ZOOM = 10   # never zoom out past the Chicago area
# Trip ends outside this box (lat, lng) are treated as bad coordinates.
CHICAGO_BOUNDS = ((41.5, 42.3), (-88.2, -87.4))
# Dot colors (RGBA): trip ends in the card outline blue, this station red.
TRIP_END_COLOR = [38, 125, 166, 170]     # #267DA6
THIS_STATION_COLOR = [216, 33, 41, 255]  # #D82129
# Dot sizes, in pixels at the map's starting zoom. A trip-end dot's radius
# is TRIP_DOT_PX x the square root of its trip count, so dot area is
# proportional to the count (1 trip: 1.25 px, 4 trips: 2.5 px, 64 trips: 10 px).
# The map draws radii in meters, so they're converted at the starting zoom;
# dots then grow as you zoom in, within the pixel limits below.
TRIP_DOT_PX = 1.25
TRIP_DOT_MIN_PX, TRIP_DOT_MAX_PX = 0.5, 60
THIS_STATION_DOT_PX = 3
THIS_STATION_DOT_MIN_PX, THIS_STATION_DOT_MAX_PX = 2, 8

# Per direction: the clickable word in the title, what the dots are, and
# wording for the caption and tooltips.
TRIP_MAP_DIRECTIONS = {
    "went": {
        "word": "went", "switch_to": "came_from",
        "points": "End points", "trips": "trips that started here",
        "dots": "ended",
        "no_station": "No station (bike left outside a dock)",
        "none": "No trips started here in the loaded data.",
    },
    "came_from": {
        "word": "came from", "switch_to": "went",
        "points": "Start points", "trips": "trips that ended here",
        "dots": "started",
        "no_station": "No station (bike picked up outside a dock)",
        "none": "No trips ended here in the loaded data.",
    },
}

# Most suggestions shown under the search bar.
MAX_SEARCH_SUGGESTIONS = 10

# Page-wide CSS:
# - The three cards in the top row stretch to the same height.
# - The search bar sits above everything, so its suggestions overlay the
#   page instead of pushing it down.
PAGE_CSS = """
<style>
.st-key-top_row [data-testid="stHorizontalBlock"] { align-items: stretch; }
.st-key-top_row [data-testid="stColumn"] {
    display: flex; flex-direction: column;
}
.st-key-top_row [data-testid="stColumn"] > [data-testid="stVerticalBlock"] {
    flex: 1;
}
.st-key-card_left, .st-key-card_middle, .st-key-card_right {
    flex: 1;
    border-radius: 0 !important;   /* square corners on the cards */
    border-color: #267DA6 !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(> .st-key-card_left),
[data-testid="stVerticalBlockBorderWrapper"]:has(> .st-key-card_middle),
[data-testid="stVerticalBlockBorderWrapper"]:has(> .st-key-card_right) {
    border-radius: 0 !important;
    border-color: #267DA6 !important;
}
.st-key-card_middle h3, .st-key-card_right h3 { text-align: center; }
.st-key-station_search {
    position: relative; z-index: 1000; overflow: visible;
}
</style>
"""

# Footer at the bottom of every page.
FOOTER_HTML = """
<style>
.site-footer {
    margin-top: 48px; padding-top: 12px;
    border-top: 1px solid rgba(128, 128, 128, 0.3);
    text-align: center; font-size: 0.8rem; opacity: 0.65;
}
.site-footer a { color: inherit; }
</style>
<div class="site-footer">
  Not an official Divvy or CDOT website. All data from Divvy
  (<a href="https://divvybikes.com/system-data" target="_blank"
      rel="noopener">https://divvybikes.com/system-data</a>).
  Made by David Barry.
</div>
"""

# --------------------------------------------------
# Station search component (Streamlit custom component, v2)
# --------------------------------------------------
# Renders in the page itself (no iframe), so the suggestion list can float
# over the content below. Suggestions are filtered in the browser as you
# type; picking one sends its station_id back to Python as `selected`.

STATION_SEARCH_HTML = """
<div class="ss-wrap">
  <div class="ss-box">
    <svg class="ss-icon" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="10.5" cy="10.5" r="6.5"></circle>
      <line x1="15.5" y1="15.5" x2="21" y2="21"></line>
    </svg>
    <input type="text" placeholder="Search stations" autocomplete="off"
           spellcheck="false" aria-label="Search stations">
  </div>
  <ul class="ss-list" role="listbox" hidden></ul>
</div>
"""

STATION_SEARCH_CSS = """
:host { display: block; }
.ss-wrap { position: relative; font-family: var(--st-font, inherit); }
.ss-box {
    display: flex; align-items: center; gap: 8px;
    padding: 7px 16px;
    border: 1px solid var(--st-border-color, rgba(128, 128, 128, 0.4));
    border-radius: 999px;
    background: var(--st-secondary-background-color, #f0f2f6);
}
.ss-box:focus-within { border-color: var(--st-primary-color, #ff4b4b); }
.ss-icon {
    width: 16px; height: 16px; flex: none;
    fill: none; stroke: var(--st-text-color, #31333f);
    stroke-width: 2.2; stroke-linecap: round; opacity: 0.6;
}
.ss-box input {
    flex: 1; min-width: 0;
    border: none; outline: none; background: transparent;
    color: var(--st-text-color, #31333f);
    font: inherit; font-size: 1rem;
}
.ss-list {
    position: absolute; top: calc(100% + 6px); right: 0; z-index: 1000;
    min-width: 100%; width: max-content; max-width: min(440px, 90vw);
    max-height: 360px; overflow-y: auto;
    margin: 0; padding: 4px; list-style: none;
    background: var(--st-background-color, #ffffff);
    color: var(--st-text-color, #31333f);
    border: 1px solid var(--st-border-color, rgba(128, 128, 128, 0.4));
    border-radius: 12px;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.18);
}
.ss-list[hidden] { display: none; }
.ss-list li {
    padding: 6px 10px; border-radius: 8px; cursor: pointer;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.ss-list li.active {
    background: var(--st-secondary-background-color, #f0f2f6);
}
.ss-list li.ss-empty { opacity: 0.6; cursor: default; }
"""

STATION_SEARCH_JS = """
export default function (component) {
    const { parentElement, data, setTriggerValue } = component;
    const input = parentElement.querySelector("input");
    const list = parentElement.querySelector(".ss-list");

    // Latest station list from Python (refreshed on every rerun).
    input._stations = (data && data.stations) || [];
    input._max = (data && data.max) || 10;
    if (input.dataset.bound) return;   // listeners already attached
    input.dataset.bound = "1";

    let shown = [];      // [station_id, label] pairs in the list
    let active = -1;     // index of the highlighted suggestion

    // Every typed word must appear in the name; an exact station_id also
    // matches. Names that start with the first word come first.
    function search(text) {
        const words = text.toLowerCase().replace(/&/g, " ")
            .split(/\\s+/).filter(Boolean);
        if (!words.length) return [];
        const typed = text.trim();
        const hits = input._stations.filter(([id, label]) => {
            if (id === typed) return true;
            const name = label.toLowerCase();
            return words.every((w) => name.includes(w));
        });
        const starts = hits.filter(([, l]) => l.toLowerCase().startsWith(words[0]));
        const rest = hits.filter(([, l]) => !l.toLowerCase().startsWith(words[0]));
        return starts.concat(rest).slice(0, input._max);
    }

    function close() {
        list.hidden = true;
        shown = [];
        active = -1;
    }

    function render() {
        list.replaceChildren();
        if (!input.value.trim()) { close(); return; }
        shown = search(input.value);
        if (!shown.length) {
            const li = document.createElement("li");
            li.className = "ss-empty";
            li.textContent = "No matching stations";
            list.appendChild(li);
        }
        shown.forEach(([id, label], i) => {
            const li = document.createElement("li");
            li.textContent = label;
            li.setAttribute("role", "option");
            if (i === active) li.className = "active";
            // mousedown (not click) so it fires before the input blurs.
            li.addEventListener("mousedown", (e) => {
                e.preventDefault();
                pick(id);
            });
            li.addEventListener("mouseenter", () => setActive(i));
            list.appendChild(li);
        });
        list.hidden = false;
    }

    function setActive(i) {
        active = i;
        [...list.children].forEach((li, j) =>
            li.classList.toggle("active", j === active));
        const li = list.children[active];
        if (li) li.scrollIntoView({ block: "nearest" });
    }

    function pick(id) {
        input.value = "";
        close();
        input.blur();
        setTriggerValue("selected", id);
    }

    input.addEventListener("input", () => { active = -1; render(); });
    input.addEventListener("focus", render);
    input.addEventListener("blur", close);
    input.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" && shown.length) {
            e.preventDefault();
            setActive((active + 1) % shown.length);
        } else if (e.key === "ArrowUp" && shown.length) {
            e.preventDefault();
            setActive((active - 1 + shown.length) % shown.length);
        } else if (e.key === "Enter" && shown.length) {
            e.preventDefault();
            pick(shown[Math.max(active, 0)][0]);
        } else if (e.key === "Escape") {
            input.value = "";
            close();
        }
    });
}
"""

station_search = st.components.v2.component(
    "station_search",
    html=STATION_SEARCH_HTML,
    css=STATION_SEARCH_CSS,
    js=STATION_SEARCH_JS,
)

# --------------------------------------------------
# Trip map title component (Streamlit custom component, v2)
# --------------------------------------------------
# A heading whose last word ("went" / "came from") is clickable; clicking
# it (or Enter / Space on it) sends a `toggle` trigger to Python.

TRIP_TITLE_CSS = """
:host { display: block; }
.tt {
    margin: 0;
    text-align: center;
    font-family: var(--st-heading-font, var(--st-font, inherit));
    font-size: 1.5rem; font-weight: 700; line-height: 1.3;
    color: var(--st-text-color, #31333f);
}
.tt-toggle {
    color: #267DA6;
    cursor: pointer;
    text-decoration: underline dotted;
    text-decoration-thickness: 2px;
    text-underline-offset: 4px;
}
.tt-toggle:hover, .tt-toggle:focus-visible {
    text-decoration-style: solid;
    outline: none;
}
"""

TRIP_TITLE_JS = """
export default function (component) {
    const { parentElement, data, setTriggerValue } = component;
    let title = parentElement.querySelector(".tt");
    if (!title) {
        title = document.createElement("div");
        title.className = "tt";
        title.setAttribute("role", "heading");
        title.setAttribute("aria-level", "3");
        parentElement.appendChild(title);
    }
    // Rebuilt on every rerun, so the word and its listeners stay current.
    const word = document.createElement("span");
    word.className = "tt-toggle";
    word.textContent = data.word;
    word.title = data.hint;
    word.tabIndex = 0;
    word.setAttribute("role", "button");
    const flip = () => setTriggerValue("toggle", Date.now());
    word.addEventListener("click", flip);
    word.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            flip();
        }
    });
    title.replaceChildren(document.createTextNode(data.before), word);
}
"""

trip_map_title = st.components.v2.component(
    "trip_map_title",
    css=TRIP_TITLE_CSS,
    js=TRIP_TITLE_JS,
)

# Left card: station name, bio lines and yearly table.
BIO_CSS = """
<style>
.bio-name {
    font-size: 2rem; font-weight: 700; line-height: 1.15;
    margin: 0 0 2px 0; text-align: center;
}
.bio-note {
    opacity: 0.65; font-size: 0.9rem; margin-bottom: 6px;
    text-align: center;
}
/* One centered line per item: "Label: value". */
.bio-lines {
    text-align: center;
    font-size: 0.95rem; line-height: 1.6;
    margin: 8px 0 14px 0;
}
.bio-label { opacity: 0.65; }
.yr-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.85rem;
    font-variant-numeric: tabular-nums;
}
.yr-table th {
    text-align: right; font-weight: 600; opacity: 0.7;
    padding: 3px 6px; border-bottom: 1px solid rgba(128, 128, 128, 0.4);
}
.yr-table td {
    text-align: right; padding: 3px 6px; white-space: nowrap;
    border-bottom: 1px solid rgba(128, 128, 128, 0.15);
}
.yr-table th:first-child, .yr-table td:first-child { text-align: left; }
.yr-avg { opacity: 0.6; }
</style>
"""

PERCENTILE_CSS = """
<style>
.pct-group { margin-bottom: 12px; }
.pct-row {
    display: grid;
    grid-template-columns: 150px 1fr 64px;
    align-items: center;
    column-gap: 12px;
    height: 34px;
}
.pct-value {
    text-align: right;
    opacity: 0.7;
    font-variant-numeric: tabular-nums;
}
/* The track is as tall as the dot. To the left of the dot, the fill is
   that full height; to the right, only the thin line shows. The line and
   fill start 14px (half a dot) before 0, so a dot at 0 or 100 stays inside
   the bar. Line and fill are plain rectangles (square corners). */
.pct-track {
    position: relative;
    height: 28px;
    margin: 0 14px;
}
.pct-line {
    position: absolute;
    left: -14px; right: -14px; top: 50%;
    height: 6px;
    transform: translateY(-50%);
}
.pct-fill {
    position: absolute;
    left: -14px; top: 0; bottom: 0;
}
/* Reference lines at PERCENTILE_TICKS: full slider height, drawn over the
   thin line and the fill, but under the dot. */
.pct-tick {
    position: absolute;
    top: 0; bottom: 0;
    width: 1px;
    transform: translateX(-0.5px);
}
.pct-dot {
    position: absolute;
    top: 50%;
    width: 28px; height: 28px;
    border-radius: 50%;
    transform: translate(-50%, -50%);
    display: flex; align-items: center; justify-content: center;
    font-size: 0.95rem; font-weight: 700;
    font-variant-numeric: tabular-nums;
}
/* Center the digits themselves, not the font's line box (which has extra
   room above the digits and makes them sit high). `text-box` trims the
   line box to the digits' height (Chrome, Edge, Safari); line-height: 1
   is the fallback elsewhere. */
.pct-num {
    display: block;
    line-height: 1;
    text-box: trim-both cap alphabetic;
}
</style>
"""


# --------------------------------------------------
# Helpers
# --------------------------------------------------

def fmt_date(ts):
    return f"{ts:%b} {ts.day}, {ts.year}"


def hour_label(hour):
    """0 -> '12a', 13 -> '1p'."""
    return f"{hour % 12 or 12}{'a' if hour < 12 else 'p'}"


def ordinal(n):
    """1 -> '1st', 12 -> '12th', 23 -> '23rd'."""
    suffix = "th"
    if not 10 <= n % 100 <= 20:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def theme_type():
    try:
        return st.context.theme.type or "light"
    except AttributeError:
        return "light"


def _rgb(hex_color):
    return [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]


def percentile_color(pct, part):
    """
    Color for pct, blended between the two nearest PERCENTILE_STOPS.
    part is "bar" or "dot".
    """
    i = 1 if part == "bar" else 2
    if pct <= PERCENTILE_STOPS[0][0]:
        return PERCENTILE_STOPS[0][i]
    for lo, hi in zip(PERCENTILE_STOPS, PERCENTILE_STOPS[1:]):
        if pct <= hi[0]:
            t = (pct - lo[0]) / (hi[0] - lo[0])
            mixed = [round(a + (b - a) * t)
                     for a, b in zip(_rgb(lo[i]), _rgb(hi[i]))]
            return "#{:02x}{:02x}{:02x}".format(*mixed)
    return PERCENTILE_STOPS[-1][i]


def plural(n, unit):
    return f"{n:,} {unit}{'' if n == 1 else 's'}"


def fmt_span(first_day, last_day):
    """
    Days from first_day to last_day, counting both ends.
    Under a year: '245 days'. A year or more: '1 year and 23 days',
    '1 year, 3 months, and 9 days'.
    """
    span = relativedelta(last_day + timedelta(days=1), first_day)
    if span.years < 1:
        return plural((last_day - first_day).days + 1, "day")
    parts = [
        plural(n, unit)
        for n, unit in [(span.years, "year"), (span.months, "month"),
                        (span.days, "day")]
        if n
    ]
    if len(parts) < 3:
        return " and ".join(parts)
    return f"{parts[0]}, {parts[1]}, and {parts[2]}"


def service_window(info, data_end):
    """(first day, last day) in service, or None if no trips are loaded."""
    first = info["first_trip_at"]
    if pd.isna(first):
        return None
    last = info["last_trip_at"] if info["is_retired"] else data_end
    return first.date(), last.date()


def service_stats(info, data_start, data_end):
    """(first day in service, days in service) as display text."""
    window = service_window(info, data_end)
    if window is None:
        return "No trips in loaded data", "—"
    first, last = window
    span = fmt_span(first, last)
    # Trips this early mean the station was likely open before the data.
    if first <= data_start.date() + timedelta(days=2):
        return (f"Before {fmt_date(data_start)} (start of loaded data)",
                f"At least {span}")
    return fmt_date(first), span


def cross_streets(name):
    parts = [p.strip() for p in name.split("&")]
    return " / ".join(parts) if len(parts) > 1 else "—"


def street_view_key():
    try:
        return keyring.get_password("DivvyWorkbench", "google_maps")
    except Exception:
        return None


def build_monthly_table(stats, days_per_month):
    """One row per month plus a Total row (always last)."""
    months = stats[~stats["is_total"]].merge(
        days_per_month, on="month", how="left"
    )
    total = stats[stats["is_total"]].iloc[0].copy()
    for col in ["days", "weekday_days", "weekend_days"]:
        total[col] = months[col].sum()

    table = pd.concat([months, total.to_frame().T], ignore_index=True)
    for col in ["days", "weekday_days", "weekend_days", "departures",
                "arrivals", "member_share", "ebike_share", "median_min"]:
        table[col] = pd.to_numeric(table[col])
    table["total"] = table["departures"] + table["arrivals"]
    table["per_day"] = table["total"] / table["days"]
    table["member_share"] *= 100
    table["ebike_share"] *= 100
    table["label"] = [
        "Total" if row.is_total else f"{row.month:%b %Y}"
        for row in table.itertuples()
    ]
    return table


def service_days_by_year(info, data_end):
    """
    Loaded days in the station's service window, counted per year
    (same day count as 'Avg per day' in the percentile rankings).
    """
    window = service_window(info, data_end)
    if window is None:
        return pd.Series(dtype=int)
    first, last = (pd.Timestamp(d) for d in window)
    days = pd.to_datetime(pd.Series(q.loaded_dates()))
    in_service = days[(days >= first) & (days <= last)]
    return in_service.dt.year.value_counts()


def build_yearly_table(stats, days_by_year):
    """One row per year, with totals, avg per day and rush hour %."""
    table = stats.copy()
    table["days"] = table["year"].map(days_by_year).fillna(0).astype(int)
    table["total"] = table["arrivals"] + table["departures"]
    table["rush_pct"] = table["rush_share"] * 100
    return table


# --------------------------------------------------
# Top bar: logo (top left) and station search (top right)
# --------------------------------------------------

def station_labels():
    """station_id -> display name ('(retired)' added for retired ones)."""
    return {
        row.station_id: row.name + (" (retired)" if row.is_retired else "")
        for row in q.station_list().itertuples()
    }


def render_top_bar():
    """
    Logo at the top left; search bar at the top right, with suggestions as
    you type. Picking a suggestion sets ?station=. Returns (station_id or
    None, the ?station= value as given).
    """
    labels = station_labels()
    current = st.query_params.get("station")

    logo_col, search_col = st.columns([3, 1], vertical_alignment="center")
    with logo_col:
        if LOGO_PATH.exists():
            st.image(str(LOGO_PATH), width=LOGO_WIDTH)
    with search_col:
        result = station_search(
            key="station_search",
            data={
                "stations": [[sid, label] for sid, label in labels.items()],
                "max": MAX_SEARCH_SUGGESTIONS,
            },
            on_selected_change=lambda: None,
        )

    picked = getattr(result, "selected", None)
    if picked in labels and picked != current:
        st.query_params["station"] = picked
        current = picked
    return (current if current in labels else None), current


# --------------------------------------------------
# Page sections
# --------------------------------------------------

def render_street_view(info):
    """Street View image, if a Google Maps key is stored."""
    key = street_view_key()
    if key:
        st.image(
            "https://maps.googleapis.com/maps/api/streetview"
            f"?size=640x280&location={info['lat']},{info['lon']}"
            f"&fov=100&key={key}",
            width="stretch",
        )


def render_location_map(info):
    """
    Fixed map of the station's location (red dot), above the station name.
    The map's controller is off, so it can't be dragged or zoomed.
    """
    here = pd.DataFrame({"lat": [info["lat"]], "lng": [info["lon"]]})
    st.pydeck_chart(
        pdk.Deck(
            layers=[pdk.Layer(
                "ScatterplotLayer", here,
                get_position=["lng", "lat"],
                get_radius=1, radius_units="meters",
                radius_min_pixels=LOCATION_DOT_PX,
                radius_max_pixels=LOCATION_DOT_PX,
                get_fill_color=THIS_STATION_COLOR,
                stroked=True, get_line_color=[255, 255, 255],
                line_width_min_pixels=2, line_width_max_pixels=2,
            )],
            initial_view_state=pdk.ViewState(
                latitude=info["lat"], longitude=info["lon"],
                zoom=LOCATION_MAP_ZOOM,
            ),
            views=[pdk.View(type="MapView", controller=False)],
            map_style="dark" if theme_type() == "dark" else "light",
        ),
        height=LOCATION_MAP_HEIGHT,
    )


def render_bio(info, data_start, data_end):
    """Station name, retired note, and four centered "Label: value" lines."""
    capacity = info["capacity"]
    first_day, days_in_service = service_stats(info, data_start, data_end)
    rows = [
        ("Cross streets", cross_streets(info["name"])),
        ("First day in service", first_day),
        ("Days in service", days_in_service),
        ("Docks", "—" if pd.isna(capacity) else f"{int(capacity)}"),
    ]
    note = (
        f'<div class="bio-note">Retired station · last trip '
        f'{fmt_date(info["last_trip_at"])}</div>'
        if info["is_retired"] else ""
    )
    lines = "".join(
        f'<div><span class="bio-label">{label}:</span> '
        f'{html.escape(value)}</div>'
        for label, value in rows
    )
    st.html(
        BIO_CSS
        + f'<div class="bio-name">{html.escape(info["name"])}</div>'
        + note
        + f'<div class="bio-lines">{lines}</div>'
    )


def render_yearly_table(table):
    """Small HTML table: one row per year in service."""
    def cell(count, days):
        avg = f"{count / days:.1f}" if days else "—"
        return f'{int(count):,} <span class="yr-avg">({avg})</span>'

    rows = "".join(
        "<tr>"
        f"<td>{row.year}</td>"
        f"<td>{cell(row.arrivals, row.days)}</td>"
        f"<td>{cell(row.departures, row.days)}</td>"
        f"<td>{cell(row.total, row.days)}</td>"
        f"<td>{row.rush_pct:.0f}%</td>"
        "</tr>"
        for row in table.itertuples()
    )
    st.html(
        BIO_CSS
        + '<table class="yr-table"><thead><tr>'
          "<th>Year</th><th>Arrivals</th><th>Departures</th>"
          "<th>Total</th><th>Rush hour %</th>"
          f"</tr></thead><tbody>{rows}</tbody></table>"
    )
    st.caption(
        "Avg per day in parentheses: loaded days the station was in service "
        "that year, including days with no trips.\n\n"
        "Rush hour % is the share "
        f"of all arrivals and departures that fall on a weekday (Mon–Fri) "
        f"from {RUSH_HOUR_LABEL}; holidays count as weekdays."
    )


def trip_points(trips, words):
    """
    One row per location of the trips' other end (that end's station, or
    the trip's own coordinates if it didn't start/end at a station), with
    how many of the trips are there.
    """
    (lat_lo, lat_hi), (lng_lo, lng_hi) = CHICAGO_BOUNDS
    trips = trips[trips["lat"].between(lat_lo, lat_hi)
                  & trips["lng"].between(lng_lo, lng_hi)]
    points = (
        trips.assign(place=trips["other_station_name"]
                     .fillna(words["no_station"]))
        .groupby(["lat", "lng", "place"], as_index=False)
        .agg(trips=("ride_id", "count"))
    )
    points["label"] = [
        f"{row.place}: {plural(row.trips, 'trip')}"
        for row in points.itertuples()
    ]
    return points


def fit_view(lats, lngs, width_px=420, padding=0.8):
    """
    Map view centered on the points, zoomed so they all fit in a map about
    width_px x TRIP_MAP_HEIGHT pixels (using `padding` of that space).
    Zoom is kept between TRIP_MAP_MIN_ZOOM and TRIP_MAP_MAX_ZOOM.
    """
    def merc_y(lat):  # Web Mercator y, in radians
        return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))

    lat_lo, lat_hi = min(lats), max(lats)
    lng_lo, lng_hi = min(lngs), max(lngs)
    y_span = merc_y(lat_hi) - merc_y(lat_lo)
    lng_span = lng_hi - lng_lo

    # At zoom z the world is 256 * 2**z pixels wide.
    zooms = [TRIP_MAP_MAX_ZOOM]
    if lng_span > 0:
        zooms.append(math.log2(width_px * padding * 360 / (256 * lng_span)))
    if y_span > 0:
        zooms.append(math.log2(
            TRIP_MAP_HEIGHT * padding * 2 * math.pi / (256 * y_span)))
    zoom = max(TRIP_MAP_MIN_ZOOM, min(zooms))

    center_y = (merc_y(lat_lo) + merc_y(lat_hi)) / 2
    center_lat = math.degrees(2 * math.atan(math.exp(center_y)) - math.pi / 2)
    return pdk.ViewState(
        latitude=center_lat,
        longitude=(lng_lo + lng_hi) / 2,
        zoom=zoom,
    )


def flip_trip_map():
    """Title click: switch the map between 'went' and 'came from'."""
    current = st.session_state.get("trip_map_direction", "went")
    st.session_state.trip_map_direction = (
        TRIP_MAP_DIRECTIONS[current]["switch_to"]
    )


def render_trip_map(station_id, info):
    """
    Map: where the most recent RECENT_TRIPS trips from here went, or where
    the most recent RECENT_TRIPS trips to here came from. Clicking the last
    word of the title switches between the two (kept across stations).
    """
    direction = st.session_state.setdefault("trip_map_direction", "went")
    words = TRIP_MAP_DIRECTIONS[direction]
    other = TRIP_MAP_DIRECTIONS[words["switch_to"]]
    trip_map_title(
        key="trip_map_title",
        data={
            "before": f"Where the last {RECENT_TRIPS} trips ",
            "word": words["word"],
            "hint": f"Click to see where they {other['word']}",
        },
        on_toggle_change=flip_trip_map,
    )

    trips = q.recent_trips(station_id, direction, RECENT_TRIPS)
    if trips.empty:
        st.info(words["none"])
        return

    points = trip_points(trips, words)
    here = pd.DataFrame({
        "lat": [info["lat"]], "lng": [info["lon"]],
        "label": [f"{info['name']} (this station)"],
    })

    view = fit_view(
        list(points["lat"]) + [info["lat"]],
        list(points["lng"]) + [info["lon"]],
    )

    # Meters per pixel at the starting zoom (Web Mercator), to turn the
    # pixel dot sizes into meters.
    m_per_px = (156543.034 * math.cos(math.radians(view.latitude))
                / 2 ** view.zoom)
    points["radius"] = TRIP_DOT_PX * points["trips"] ** 0.5 * m_per_px

    layers = [
        pdk.Layer(
            "ScatterplotLayer", points,
            get_position=["lng", "lat"],
            get_radius="radius",
            radius_min_pixels=TRIP_DOT_MIN_PX,
            radius_max_pixels=TRIP_DOT_MAX_PX,
            get_fill_color=TRIP_END_COLOR,
            stroked=True, get_line_color=[255, 255, 255],
            line_width_min_pixels=1, line_width_max_pixels=1,
            pickable=True,
        ),
        pdk.Layer(
            "ScatterplotLayer", here,
            get_position=["lng", "lat"],
            get_radius=THIS_STATION_DOT_PX * m_per_px,
            radius_min_pixels=THIS_STATION_DOT_MIN_PX,
            radius_max_pixels=THIS_STATION_DOT_MAX_PX,
            get_fill_color=THIS_STATION_COLOR,
            stroked=True, get_line_color=[255, 255, 255],
            line_width_min_pixels=1, line_width_max_pixels=1,
            pickable=True,
        ),
    ]
    st.pydeck_chart(
        pdk.Deck(layers=layers, initial_view_state=view,
                 map_style="dark" if theme_type() == "dark" else "light",
                 tooltip={"text": "{label}"}),
        height=TRIP_MAP_HEIGHT,
    )

    newest, oldest = trips["at"].iloc[0], trips["at"].iloc[-1]
    st.caption(
        f"{words['points']} of the {len(trips)} most recent {words['trips']} "
        f"({fmt_date(oldest)} – {fmt_date(newest)}). Bigger dots mean more "
        f"trips {words['dots']} there; red is this station. Click "
        f"“{words['word']}” to see where trips {other['word']}."
    )


def percentile_row(label, value, kind, pct, ranked_stations, colors):
    """
    One slider: label, thick fill up to a numbered dot at pct, thin line
    after it, and the raw value ('12.3/day' or '34%').
    """
    bar_color = percentile_color(pct, "bar")
    dot_color = percentile_color(pct, "dot")
    if kind == "share":
        shown = f"{value * 100:.0f}%"
        tip_value = f"{value * 100:.1f}% of arrivals and departures"
    else:
        shown = f"{value:.1f}/day"
        tip_value = f"{value:.1f} per day"
    tip = (f"{label}: {tip_value}, {ordinal(pct)} percentile "
           f"of {ranked_stations:,} stations")
    ticks = "".join(
        f'<div class="pct-tick" style="left:{t}%; '
        f'background:{colors["tick"]}"></div>'
        for t in PERCENTILE_TICKS
    )
    return f"""
<div class="pct-row" title="{tip}">
  <div>{label}</div>
  <div class="pct-track">
    <div class="pct-line" style="background:{colors['track']}"></div>
    <div class="pct-fill"
         style="width:calc({pct}% + 14px); background:{bar_color}"></div>
    {ticks}
    <div class="pct-dot" style="left:{pct}%; background:{dot_color};
         color:#ffffff; box-shadow:0 0 0 2px {colors['surface']}">
      <span class="pct-num">{pct}</span>
    </div>
  </div>
  <div class="pct-value">{shown}</div>
</div>"""


def render_percentiles(p):
    """%tile sliders vs. all ranked stations (Baseball Savant style)."""
    if not p["is_ranked"]:
        st.info(
            f"Not ranked: {int(p['days'])} days in service in "
            f"{PERCENTILE_PERIOD}; rankings need {MIN_RANKED_DAYS} or more."
        )
        return

    colors = PERCENTILE_COLORS[theme_type()]
    n = int(p["ranked_stations"])
    # Rows whose columns aren't in `station_percentiles` yet (built before
    # build_app_tables.py added them) are skipped.
    groups = "".join(
        '<div class="pct-group">'
        + "".join(
            percentile_row(label, float(p[value_col]), kind,
                           int(p[pct_col]), n, colors)
            for label, value_col, pct_col, kind in group
            if pct_col in p.index and pd.notna(p[pct_col])
        )
        + "</div>"
        for group in PERCENTILE_GROUPS
    )
    st.html(PERCENTILE_CSS + groups)


def render_headline_metrics(table):
    """Whole-period numbers from the Total row."""
    t = table.iloc[-1]
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Departures", f"{int(t['departures']):,}")
    m2.metric("Arrivals", f"{int(t['arrivals']):,}")
    m3.metric("Total per day", f"{t['per_day']:,.1f}")
    m4.metric("Member %", f"{t['member_share']:.0f}%")
    m5.metric("E-bike %", f"{t['ebike_share']:.0f}%")


def render_monthly_table(table):
    NumberColumn = st.column_config.NumberColumn
    st.dataframe(
        table[[
            "label", "days", "departures", "arrivals", "total", "per_day",
            "member_share", "ebike_share", "median_min",
        ]],
        hide_index=True,
        column_config={
            "label": "Month",
            "days": NumberColumn("Days", format="%d"),
            "departures": NumberColumn("Departures", format="localized"),
            "arrivals": NumberColumn("Arrivals", format="localized"),
            "total": NumberColumn("Total", format="localized"),
            "per_day": NumberColumn("Per day", format="%.1f"),
            "member_share": NumberColumn("Member %", format="%.0f%%"),
            "ebike_share": NumberColumn("E-bike %", format="%.0f%%"),
            "median_min": NumberColumn(
                "Median trip (min)", format="%.1f",
                help="Median duration of departures from this station.",
            ),
        },
    )
    st.caption(
        "Member % and E-bike % are shares of all departures and arrivals. "
        "Per day uses days with loaded data in each month."
    )


def hourly_long(counts, days):
    """24 hours x 2 series, with avg per day, ready for the bar chart."""
    hourly = (
        counts.set_index("hour")[["arrivals", "departures"]]
        .reindex(range(24), fill_value=0)
        .rename_axis("hour")
        .reset_index()
    )
    long = hourly.melt(
        id_vars="hour",
        value_vars=["arrivals", "departures"],
        var_name="series",
        value_name="trips",
    )
    long["series"] = long["series"].str.capitalize()
    long["avg"] = long["trips"] / days if days else 0.0
    long["hour_label"] = long["hour"].map(hour_label)
    return long


def hourly_bar_chart(long, y_max):
    """Grouped bars (arrivals, departures) by hour, on a fixed y-scale."""
    series = ["Arrivals", "Departures"]
    return (
        alt.Chart(long)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            x=alt.X(
                "hour_label:N",
                sort=[hour_label(h) for h in range(24)],
                title="Hour of day",
                scale=alt.Scale(paddingInner=0.25),
                axis=alt.Axis(labelAngle=0, values=[
                    hour_label(h) for h in range(0, 24, 3)
                ]),
            ),
            xOffset=alt.XOffset(
                "series:N", sort=series, scale=alt.Scale(paddingInner=0.08)
            ),
            y=alt.Y(
                "avg:Q",
                title="Avg per day",
                scale=alt.Scale(domain=[0, y_max], nice=True),
            ),
            color=alt.Color(
                "series:N",
                scale=alt.Scale(
                    domain=series, range=SERIES_COLORS[theme_type()]
                ),
                legend=alt.Legend(title=None, orient="top"),
            ),
            tooltip=[
                alt.Tooltip("hour_label:N", title="Hour"),
                alt.Tooltip("series:N", title="Series"),
                alt.Tooltip("avg:Q", title="Avg per day", format=".1f"),
                alt.Tooltip("trips:Q", title="Total", format=","),
            ],
        )
        .properties(height=300)
        .configure(font=CHART_FONT)
    )


def render_hourly_weekday_weekend(station_id, weekday_days, weekend_days):
    """Two hourly charts side by side: weekdays (left), weekends (right)."""
    counts = q.hourly_counts(station_id)
    panels = {
        "Weekdays": (hourly_long(counts[~counts["is_weekend"]], weekday_days),
                     weekday_days),
        "Weekends": (hourly_long(counts[counts["is_weekend"]], weekend_days),
                     weekend_days),
    }
    # Shared y-scale so bar heights compare across the two charts.
    y_max = max(float(long["avg"].max()) for long, _ in panels.values()) or 1

    for col, (title, (long, days)) in zip(st.columns(2), panels.items()):
        with col:
            st.markdown(f"**{title}** · avg over {days:,} days")
            st.altair_chart(hourly_bar_chart(long, y_max))

    st.caption(
        "Same period as the monthly stats below; weekends are Sat–Sun, "
        "holidays count as weekdays. Departures are counted by start hour "
        "and day, arrivals by end hour and day."
    )


def daily_usage_frame(counts, loaded, start, end):
    """
    One row per loaded day in [start, end], with arrivals + departures.
    `segment` changes at every gap in loaded days, so the line breaks there.
    """
    df = pd.DataFrame({"day": pd.date_range(start, end, freq="D")})
    counts = counts.assign(day=pd.to_datetime(counts["day"]))
    df = df.merge(counts, on="day", how="left")

    is_loaded = df["day"].isin(pd.to_datetime(loaded))
    df["departures"] = df["departures"].fillna(0).astype(int)
    df["arrivals"] = df["arrivals"].fillna(0).astype(int)
    df["total"] = df["departures"] + df["arrivals"]

    df["segment"] = (is_loaded != is_loaded.shift()).cumsum()
    return df[is_loaded]


def render_daily_usage(station_id, end_day, n_days=100):
    """Line of arrivals + departures per day, last n_days of loaded data."""
    end = pd.Timestamp(end_day).normalize()
    start = end - pd.Timedelta(days=n_days - 1)
    df = daily_usage_frame(
        q.daily_counts(station_id, start.date()), q.loaded_dates(), start, end
    )
    if df.empty:
        st.info("No loaded data in this window.")
        return

    color = SERIES_COLORS[theme_type()][0]
    hover = alt.selection_point(
        fields=["day"], nearest=True, on="pointerover",
        clear="pointerout", empty=False,
    )
    base = alt.Chart(df).encode(
        x=alt.X("day:T", title=None, axis=alt.Axis(format="%b %-d")),
    )
    line = base.mark_line(strokeWidth=2, color=color).encode(
        y=alt.Y("total:Q", title="Arrivals + departures"),
        detail="segment:N",
    )
    points = base.mark_point(size=80, filled=True, color=color).encode(
        y="total:Q",
        opacity=alt.condition(hover, alt.value(1), alt.value(0)),
        tooltip=[
            alt.Tooltip("day:T", title="Date", format="%a %b %-d, %Y"),
            alt.Tooltip("total:Q", title="Total", format=","),
            alt.Tooltip("arrivals:Q", title="Arrivals", format=","),
            alt.Tooltip("departures:Q", title="Departures", format=","),
        ],
    ).add_params(hover)
    rule = (
        base.mark_rule(color="gray", opacity=0.4)
        .transform_filter(hover)
    )
    st.altair_chart(
        alt.layer(line, rule, points)
        .properties(height=260)
        .configure(font=CHART_FONT)
    )

    st.caption(
        f"{fmt_date(start)} – {fmt_date(end)} (ends at the last loaded day). "
        "Breaks in the line are days with no loaded data."
    )


# --------------------------------------------------
# Layout
# --------------------------------------------------

def main():
    st.set_page_config(page_title="Divvy Savant", layout="wide",
                   initial_sidebar_state="collapsed",
                   page_icon=str(FAVICON_PATH))

    st.html(PAGE_CSS)
    station_id, requested = render_top_bar()
    if station_id is None:
        st.title("Station Savant")
        if requested:
            st.warning(f"No station with ID `{requested}`.")
        st.info("Search for a station in the bar at the top right.")
        return

    info = q.station_info(station_id)
    bounds, days_per_month = q.data_window()
    data_start, data_end = bounds["data_start"], bounds["data_end"]

    # Above the fold, as three outlined cards of equal height:
    # bio + yearly stats | percentile sliders | graphics.
    with st.container(key="top_row"):
        left, middle, right = st.columns(3, gap="medium")

    with left, st.container(border=True, key="card_left"):
        render_street_view(info)
        render_location_map(info)
        render_bio(info, data_start, data_end)
        yearly = q.yearly_stats(station_id)
        if not yearly.empty:
            render_yearly_table(build_yearly_table(
                yearly, service_days_by_year(info, data_end)
            ))

    with middle, st.container(border=True, key="card_middle"):
        st.subheader(f"Percentile rankings ({PERCENTILE_PERIOD})")
        percentiles = q.station_percentiles(station_id)
        if percentiles is None:
            st.info(f"No trips in {PERCENTILE_PERIOD}, so no rankings.")
        else:
            render_percentiles(percentiles)

    with right, st.container(border=True, key="card_right"):
        render_trip_map(station_id, info)

    # The monthly table is built first: the hourly charts need its
    # weekday / weekend day counts, even though they're shown above it.
    stats = q.monthly_stats(station_id)
    if stats.empty or stats["departures"].sum() + stats["arrivals"].sum() == 0:
        st.info("No trips at this station in the loaded data.")
        return
    table = build_monthly_table(stats, days_per_month)

    st.subheader("Arrivals and departures by hour")
    total = table.iloc[-1]
    render_hourly_weekday_weekend(
        station_id,
        weekday_days=int(total["weekday_days"]),
        weekend_days=int(total["weekend_days"]),
    )

    st.subheader("Monthly stats")
    st.caption(
        "Docked trips only (dockless e-bike and scooter trips have no "
        f"station). Loaded data: {fmt_date(data_start)} – "
        f"{fmt_date(data_end)}."
    )
    render_headline_metrics(table)
    render_monthly_table(table)

    st.subheader("Daily usage, last 100 days")
    render_daily_usage(station_id, end_day=data_end)

main()
st.html(FOOTER_HTML)