"""The dashboard's Altair charts. Each is a description plus its data, so tests can inspect them.

The rules below come from rendering real charts (roadmap, M8 "Chart traps"):

- Weeks sit on a time axis, from week start to week end, so a missing week keeps its place.
- Bars on a time axis need an explicit baseline at 0, or they float as dashes.
- Daily frames have one row per date, null where missing, so a line breaks instead of bridging.
- One y-axis per chart: two scales can make any two series look related.
- A group's colour is fixed, so a range that hides another group never repaints it.
- No red or green for good or bad (D47). A pale column means no data, faded means week so far.
"""

from __future__ import annotations

import altair as alt
import pandas as pd

from coach.analysis.views import FEET_KINDS, FOLDED_GROUPS, MICRO_GROUP, TONNAGE_PARTS, ZONES

BLUE = "#2a78d6"
ORANGE = "#eb6834"
GREEN = "#1baf7a"
AMBER = "#eda100"
PINK = "#e87ba4"
DARK_GREEN = "#008300"
GREY = "#898781"
INK = "#52514e"
LIGHT_BLUE = "#86b6ef"
NO_DATA = "#e1e0d9"
SURFACE = "#ffffff"
SO_FAR_OPACITY = 0.45
NO_VALUE = "no value"

GROUP_COLORS = dict(zip(FOLDED_GROUPS, (BLUE, ORANGE, GREEN, AMBER, PINK, DARK_GREEN), strict=True))
GROUP_COLORS[MICRO_GROUP] = GREY  # D109: an estimate, set apart from the measured groups
FEET_COLORS = dict(zip(FEET_KINDS, (BLUE, ORANGE, GREEN), strict=True))
ZONE_COLORS = dict(zip(ZONES, ("#86b6ef", "#5598e7", "#2a78d6", "#1c5cab", "#0d366b"), strict=True))
REGION_COLORS = dict(zip(TONNAGE_PARTS, (BLUE, ORANGE, GREY, NO_DATA), strict=True))
SIDE_COLORS = {"Above the estimate": ORANGE, "Below the estimate": BLUE}
TREND_COLORS = {"Last 7 days": BLUE, "Weekly average over 28 days": GREY}
CALORIE_COLORS = {
    "7-day average": BLUE,
    "28-day average": GREY,
    "MacroFactor's estimated TDEE": ORANGE,
}
MACRO_COLORS = {"Protein": BLUE, "Carbs": ORANGE, "Fat": GREEN}
LEVEL_SHAPES = {"notable": "circle", "large": "diamond"}


def _legend() -> alt.Legend:
    return alt.Legend(orient="top", direction="horizontal", labelLimit=320, title=None)


def _color(field: str, colors: dict[str, str], title: str | None = None) -> alt.Color:
    legend = _legend() if title is None else alt.Legend(orient="top", direction="horizontal")
    return alt.Color(
        field,
        title=title,
        sort=list(colors),
        scale=alt.Scale(domain=list(colors), range=list(colors.values())),
        legend=legend,
    )


def _week_x(field: str = "start:T") -> alt.X:
    return alt.X(field, title=None, axis=alt.Axis(format="%d %b", labelAngle=0, tickCount="month"))


def _day_x(field: str = "date:T") -> alt.X:
    return alt.X(field, title=None, axis=alt.Axis(format="%d %b", labelAngle=0, labelOverlap=True))


def _week_tooltip() -> alt.Tooltip:
    return alt.Tooltip("start:T", title="Week of", format="%d %b %Y")


def _fade() -> alt.OpacityValue:
    return alt.condition(alt.datum.so_far, alt.value(SO_FAR_OPACITY), alt.value(1.0))


def no_data_layer(frame: pd.DataFrame) -> alt.Chart:
    """A pale full-height column per week in `frame`: unknown, which is not the same as 0."""
    data = frame[["start", "end"]].assign(note="no data")
    return (
        alt.Chart(data)
        .mark_rect(color=NO_DATA, opacity=0.8)
        .encode(x=_week_x(), x2="end:T", tooltip=[_week_tooltip(), alt.Tooltip("note:N", title="")])
    )


def ribbon_layer(spans: pd.DataFrame) -> alt.Chart:
    """A thin strip along the top: logged injury or illness. No strip: nothing logged or unknown."""
    return (
        alt.Chart(spans)
        .mark_rect(color=INK, opacity=0.75)
        .encode(
            x=alt.X("start:T", title=None),
            x2="end:T",
            y=alt.value(0),
            y2=alt.value(6),
            tooltip=[alt.Tooltip("note:N", title="Logged")],
        )
    )


def switch_layer(dates: list[pd.Timestamp]) -> alt.Chart:
    """A line where the watch changed: baselines restart there (D37)."""
    data = pd.DataFrame({"date": dates, "note": "The watch changed here"})
    return (
        alt.Chart(data)
        .mark_rule(color=INK, strokeWidth=1)
        .encode(x=alt.X("date:T", title=None), tooltip=[alt.Tooltip("note:N", title="")])
    )


def _layers(
    main: list,
    spans: pd.DataFrame | None = None,
    switches: list[pd.Timestamp] | None = None,
    no_data: pd.DataFrame | None = None,
) -> alt.LayerChart:
    layers = []
    if no_data is not None and len(no_data):
        layers.append(no_data_layer(no_data))
    layers += main
    if spans is not None and len(spans):
        layers.append(ribbon_layer(spans))
    if switches:
        layers.append(switch_layer(switches))
    return alt.layer(*layers)


def _unknown_weeks(weekly: pd.DataFrame, field: str) -> pd.DataFrame:
    return weekly[weekly[field].isna() & ~weekly["so_far"]]


def weekly_stack(
    long: pd.DataFrame,
    weekly: pd.DataFrame,
    value: str,
    series: str,
    colors: dict[str, str],
    unit: str,
    title: str,
    known_from: str,
    spans: pd.DataFrame | None = None,
    switches: list[pd.Timestamp] | None = None,
    legend_title: str | None = None,
    height: int = 280,
    extra_tooltip: list | None = None,
    number: str = ".0f",
) -> alt.LayerChart:
    """A stacked weekly bar. `known_from`: the weekly column whose null marks a week as no data."""
    bars = (
        alt.Chart(long)
        .mark_bar(stroke=SURFACE, strokeWidth=1)
        .encode(
            x=_week_x(),
            x2="end:T",
            y=alt.Y(f"sum({value}):Q", title=unit, stack="zero"),
            color=_color(f"{series}:N", colors, legend_title),
            order=alt.Order("order:Q"),
            opacity=_fade(),
            tooltip=[
                _week_tooltip(),
                alt.Tooltip(f"{series}:N", title=legend_title or "Part"),
                alt.Tooltip(f"sum({value}):Q", title=unit, format=number),
                *(extra_tooltip or []),
            ],
        )
    )
    chart = _layers([bars], spans, switches, _unknown_weeks(weekly, known_from))
    return chart.properties(height=height, title=title)


def weekly_load_chart(long, weekly, spans=None, switches=None) -> alt.LayerChart:
    return weekly_stack(
        long,
        weekly,
        "trimp",
        "group",
        GROUP_COLORS,
        "TRIMP",
        "Weekly load by sport (pale column: no watch data; faded: week so far)",
        "load",
        spans,
        switches,
        height=320,
        extra_tooltip=[
            alt.Tooltip("max(sessions_without_trimp):Q", title="Sessions without TRIMP"),
        ],
    )


def time_on_feet_chart(long, weekly, spans=None, switches=None) -> alt.LayerChart:
    return weekly_stack(
        long,
        weekly,
        "hours",
        "kind",
        FEET_COLORS,
        "hours",
        "Time on feet per week: running at the bottom, then hiking and walking",
        "time_on_feet_h",
        spans,
        switches,
        number=".1f",
    )


def zones_chart(long, weekly, switches=None) -> alt.LayerChart:
    return weekly_stack(
        long,
        weekly,
        "minutes",
        "zone",
        ZONE_COLORS,
        "min",
        "Running time in heart-rate zones",
        "time_ran_h",
        switches=switches,
        legend_title="% of HR reserve",
    )


def tonnage_chart(long, weekly, switches=None) -> alt.LayerChart:
    colors = dict(REGION_COLORS)
    if long.empty or not long.loc[long["region"] == "Unmapped", "kg"].gt(0).any():
        colors.pop("Unmapped")  # nothing to explain: keep the legend to what is drawn
    return weekly_stack(
        long[long["region"].isin(colors)],
        weekly,
        "kg",
        "region",
        colors,
        "kg",
        "Tonnage per week: total height, split by body region",
        "tonnage_kg",
        switches=switches,
        extra_tooltip=[
            alt.Tooltip("max(sessions_without_sets):Q", title="Sessions without set data"),
        ],
        number=",.0f",
    )


def week_bars(
    weekly: pd.DataFrame,
    field: str,
    title: str,
    unit: str,
    number: str = ".0f",
    spans: pd.DataFrame | None = None,
    switches: list[pd.Timestamp] | None = None,
    height: int = 210,
    extra_tooltip: list | None = None,
) -> alt.LayerChart:
    """One series per week: an empty slot is a real 0, a pale column is unknown."""
    bars = (
        alt.Chart(weekly[weekly[field].notna()])
        .mark_bar(color=BLUE, stroke=SURFACE, strokeWidth=2)
        .encode(
            x=_week_x(),
            x2="end:T",
            y=alt.Y(f"{field}:Q", title=unit),
            y2=alt.Y2(datum=0),
            opacity=_fade(),
            tooltip=[
                _week_tooltip(),
                alt.Tooltip(f"{field}:Q", title=unit, format=number),
                *(extra_tooltip or []),
            ],
        )
    )
    chart = _layers([bars], spans, switches, _unknown_weeks(weekly, field))
    return chart.properties(height=height, title=title)


def _as_text(values: pd.Series, number: str) -> pd.Series:
    """Tooltip text: a tooltip would print a missing value as the word "null"."""
    return values.map(lambda v: NO_VALUE if pd.isna(v) else f"{float(v):{number}}")


def _hover_rule(frame: pd.DataFrame, tooltip: list) -> alt.Chart:
    """A crosshair at the nearest date, which carries the tooltip: lines are thin targets."""
    nearest = alt.selection_point(nearest=True, on="pointerover", fields=["date"], empty=False)
    return (
        alt.Chart(frame)
        .mark_rule(color=GREY, strokeWidth=1)
        .encode(
            x=_day_x(),
            opacity=alt.condition(nearest, alt.value(0.5), alt.value(0)),
            tooltip=tooltip,
        )
        .add_params(nearest)
    )


def _date_tooltip() -> alt.Tooltip:
    return alt.Tooltip("date:T", title="Date", format="%a %d %b %Y")


def lines_chart(
    frame: pd.DataFrame,
    colors: dict[str, str],
    unit: str,
    title: str,
    height: int = 260,
    zero: bool = False,
    number: str = ".0f",
    spans: pd.DataFrame | None = None,
    switches: list[pd.Timestamp] | None = None,
) -> alt.LayerChart:
    """Series as lines on one axis, from a frame with one row per date and a column per series."""
    long = frame.melt("date", list(colors), "series", "amount")
    lines = (
        alt.Chart(long)
        .mark_line(strokeWidth=2)
        .encode(
            x=_day_x(),
            y=alt.Y("amount:Q", title=unit, scale=alt.Scale(zero=zero)),
            color=_color("series:N", colors),
        )
    )
    # Chart fields cannot safely hold every character (an apostrophe made a whole chart vanish, with
    # no error), so the tooltip reads plain field names and shows the real ones as titles.
    fields = {name: f"series_{number_}" for number_, name in enumerate(colors)}
    tooltip = [_date_tooltip()] + [
        alt.Tooltip(f"{field}:N", title=name) for name, field in fields.items()
    ]
    texts = frame[["date"]].assign(
        **{field: _as_text(frame[name], number) for name, field in fields.items()}
    )
    hover = _hover_rule(texts, tooltip)
    return _layers([lines, hover], spans, switches).properties(height=height, title=title)


def load_trend_chart(frame, spans=None, switches=None) -> alt.LayerChart:
    return lines_chart(
        frame,
        TREND_COLORS,
        "TRIMP",
        "How fast load is changing (descriptive, not a risk measure)",
        zero=True,
        spans=spans,
        switches=switches,
    )


def recovery_chart(
    frame: pd.DataFrame,
    title: str,
    unit: str,
    number: str = ".0f",
    levels: bool = True,
    spans: pd.DataFrame | None = None,
    switches: list[pd.Timestamp] | None = None,
    height: int = 205,
) -> alt.LayerChart:
    """Daily values, 7-day median as the main line, usual ± one spread, marks for levels."""
    x = _day_x()
    y = alt.Y("value:Q", title=unit, scale=alt.Scale(zero=False))
    band = (
        alt.Chart(frame)
        .mark_area(color=GREY, opacity=0.2)
        .encode(x=x, y=alt.Y("low:Q", title=unit, scale=alt.Scale(zero=False)), y2="high:Q")
    )
    usual = (
        alt.Chart(frame)
        .mark_line(color=GREY, strokeWidth=1)
        .encode(x=x, y=alt.Y("usual:Q", title=unit, scale=alt.Scale(zero=False)))
    )
    daily = alt.Chart(frame).mark_line(color=LIGHT_BLUE, strokeWidth=1).encode(x=x, y=y)
    trend = (
        alt.Chart(frame)
        .mark_line(color=BLUE, strokeWidth=2.5)
        .encode(x=x, y=alt.Y("trend:Q", title=unit, scale=alt.Scale(zero=False)))
    )
    hover = _hover_rule(
        pd.DataFrame(
            {
                "date": frame["date"],
                "value_text": _as_text(frame["value"], number),
                "usual_text": _as_text(frame["usual"], number),
                "score_text": _as_text(frame["score"], "+.1f"),
                "level_text": frame["level"].astype("object").where(frame["level"].notna(), "-"),
            }
        ),
        [
            _date_tooltip(),
            alt.Tooltip("value_text:N", title=unit),
            alt.Tooltip("usual_text:N", title="Usual"),
            alt.Tooltip("score_text:N", title="Score (+ = worse)"),
            alt.Tooltip("level_text:N", title="Level"),
        ],
    )
    main = [band, usual, daily, trend]
    marks = frame[frame["level"].notna()]
    if levels and len(marks):
        main.append(
            alt.Chart(marks)
            .mark_point(filled=True, size=70, color=BLUE, stroke=SURFACE, strokeWidth=2, opacity=1)
            .encode(
                x=x,
                y=y,
                shape=alt.Shape(
                    "level:N",
                    title=None,
                    legend=None,
                    scale=alt.Scale(domain=list(LEVEL_SHAPES), range=list(LEVEL_SHAPES.values())),
                ),
            )
        )
    main.append(hover)
    return _layers(main, spans, switches).properties(height=height, title=title)


def calories_chart(frame: pd.DataFrame) -> alt.LayerChart:
    return lines_chart(
        frame,
        CALORIE_COLORS,
        "kcal per day",
        "Calories, complete and fasting days (a gap: too few logged days)",
        height=280,
    )


def energy_balance_chart(frame: pd.DataFrame) -> alt.Chart:
    data = frame[frame["average"].notna()]
    return (
        alt.Chart(data)
        .mark_bar(stroke=SURFACE, strokeWidth=2)
        .encode(
            x=_week_x(),
            x2="end:T",
            y=alt.Y("average:Q", title="kcal per day"),
            y2=alt.Y2(datum=0),
            color=_color("side:N", SIDE_COLORS),
            tooltip=[
                _week_tooltip(),
                alt.Tooltip("average:Q", title="Average per logged day", format="+,.0f"),
                alt.Tooltip("days:Q", title="Days logged"),
            ],
        )
        .properties(height=260, title="Ate above or below MacroFactor's estimated TDEE, per week")
    )


def days_logged_chart(frame: pd.DataFrame) -> alt.Chart:
    return (
        alt.Chart(frame)
        .mark_bar(color=GREY, stroke=SURFACE, strokeWidth=2)
        .encode(
            x=_week_x(),
            x2="end:T",
            y=alt.Y("days:Q", title="days", scale=alt.Scale(domain=[0, 7])),
            y2=alt.Y2(datum=0),
            tooltip=[_week_tooltip(), alt.Tooltip("days:Q", title="Days logged")],
        )
        .properties(height=150, title="Days logged per week")
    )


def macros_chart(frame: pd.DataFrame, title: str) -> alt.LayerChart:
    return lines_chart(frame, MACRO_COLORS, "g per day", title, height=240, zero=True)


# Food and recovery, week by week (D71): stacked panels on one shared week axis, each with its own
# single y-axis. No point pairs a food value with a recovery value, no fitted line, no second axis.
FOOD_PANEL_HEIGHT = 120  # a minimum, so short panels do not collapse
FOOD_TEXTS = {  # field -> (frame column, tooltip title, number format)
    "intake_text": ("intake_vs_estimate", "Intake against the estimate, kcal a day", "+,.0f"),
    "alcohol_text": ("alcohol_days", "Days with alcohol logged", ".0f"),
    "hrv_text": ("hrv", "HRV, weekly median", ".0f"),
    "rhr_text": ("rhr", "Resting HR, weekly median, bpm", ".0f"),
    "recovery_text": ("recovery", "Morning recovery rating, weekly median", ".1f"),
}


def _food_week_hover(frame: pd.DataFrame) -> alt.Chart:
    """An invisible column per week carrying all five values, so every week has a tooltip, also
    where a panel has no value ("no value", never 0)."""
    texts = frame[["start", "end"]].assign(
        **{
            field: _as_text(frame[column], number)
            for field, (column, _t, number) in FOOD_TEXTS.items()
        }
    )
    tooltip = [_week_tooltip()] + [
        alt.Tooltip(f"{field}:N", title=title) for field, (_c, title, _n) in FOOD_TEXTS.items()
    ]
    return alt.Chart(texts).mark_rect(opacity=0).encode(x=_week_x(), x2="end:T", tooltip=tooltip)


def _food_line(frame: pd.DataFrame, column: str, unit: str) -> alt.Chart:
    """Weekly medians at mid-week, as a line with points that breaks at blank weeks."""
    return (
        alt.Chart(frame[["middle", column]])
        .mark_line(
            color=BLUE,
            strokeWidth=2,
            point=alt.OverlayMarkDef(filled=True, size=50, color=BLUE),
        )
        .encode(
            x=_week_x("middle:T"), y=alt.Y(f"{column}:Q", title=unit, scale=alt.Scale(zero=False))
        )
    )


def food_recovery_chart(frame: pd.DataFrame, switches: list[pd.Timestamp]) -> alt.VConcatChart:
    """Five panels, top to bottom: intake against MacroFactor's estimate, days with alcohol logged,
    HRV, resting HR and the morning recovery rating, each per week in its own units."""
    hover = _food_week_hover(frame)
    intake = frame[frame["intake_vs_estimate"].notna()].assign(
        side=lambda f: f["intake_vs_estimate"].map(
            lambda v: "Above the estimate" if v >= 0 else "Below the estimate"
        )
    )
    intake_bars = (
        alt.Chart(intake[["start", "end", "intake_vs_estimate", "side"]])
        .mark_bar(stroke=SURFACE, strokeWidth=2)
        .encode(
            x=_week_x(),
            x2="end:T",
            y=alt.Y("intake_vs_estimate:Q", title="kcal per day"),
            y2=alt.Y2(datum=0),
            color=_color("side:N", SIDE_COLORS),
        )
    )
    alcohol = frame[frame["alcohol_days"].notna()]
    alcohol_bars = (
        alt.Chart(alcohol[["start", "end", "alcohol_days"]])
        .mark_bar(color=GREY, stroke=SURFACE, strokeWidth=2)
        .encode(
            x=_week_x(),
            x2="end:T",
            y=alt.Y("alcohol_days:Q", title="days", scale=alt.Scale(domain=[0, 7])),
            y2=alt.Y2(datum=0),
        )
    )
    rhr = [_food_line(frame, "rhr", "bpm"), hover]
    if switches:
        rhr.append(switch_layer(switches))
    panels = [
        alt.layer(intake_bars, hover).properties(
            title="Ate above or below MacroFactor's estimate, average per logged day",
            height=FOOD_PANEL_HEIGHT + 40,
        ),
        alt.layer(alcohol_bars, hover).properties(
            title="Days with alcohol logged", height=FOOD_PANEL_HEIGHT - 20
        ),
        alt.layer(_food_line(frame, "hrv", "HRV"), hover).properties(
            title="HRV, weekly median (this watch only)", height=FOOD_PANEL_HEIGHT
        ),
        alt.layer(*rhr).properties(
            title="Resting HR, weekly median (a line where the watch changed)",
            height=FOOD_PANEL_HEIGHT,
        ),
        alt.layer(_food_line(frame, "recovery", "0 to 10"), hover).properties(
            title="Morning recovery rating, weekly median", height=FOOD_PANEL_HEIGHT
        ),
    ]
    # Fit the width to the page: Streamlit's default for stacked layers ("pad") adds the axes on
    # top of the page width, so the right edge was cut off (seen on a made-up render).
    return (
        alt.vconcat(*panels, spacing=18)
        .resolve_scale(x="shared")
        .properties(autosize=alt.AutoSizeParams(type="fit-x", contains="padding"))
    )


def weight_chart(frame: pd.DataFrame) -> alt.LayerChart:
    x = _day_x()
    dots = (
        alt.Chart(frame)
        .mark_point(filled=True, color=GREY, size=18, opacity=0.6)
        .encode(x=x, y=alt.Y("weigh_in:Q", title="kg", scale=alt.Scale(zero=False)))
    )
    average = (
        alt.Chart(frame)
        .mark_line(color=BLUE, strokeWidth=2)
        .encode(x=x, y=alt.Y("average:Q", title="kg", scale=alt.Scale(zero=False)))
    )
    hover = _hover_rule(
        pd.DataFrame(
            {
                "date": frame["date"],
                "weigh_in_text": _as_text(frame["weigh_in"], ".1f"),
                "average_text": _as_text(frame["average"], ".1f"),
            }
        ),
        [
            _date_tooltip(),
            alt.Tooltip("weigh_in_text:N", title="Weigh-in"),
            alt.Tooltip("average_text:N", title="7-day average"),
        ],
    )
    return alt.layer(dots, average, hover).properties(
        height=260, title="Weight: weigh-ins and 7-day average"
    )
