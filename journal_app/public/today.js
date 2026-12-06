// The Today tab (M8b) as plain data: what to show, given the snapshot the PC published last and
// the phone's own date. Every number and every caution comes from the PC (D54). This file only
// words dates relative to the phone's day and works out how old the snapshot is. The referee's
// card (M9) is resolved with the phone's own check-in by referee.js. It touches no DOM, so the
// tests run it directly (test/today.test.js); app.js draws the result as text.

import { resolveCard } from "./referee.js";

export const SCHEMA = 1;

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DAY_MS = 86_400_000;
const STALE_HOURS = 2; // an update older than this, on the same day, says how old it is

export const TEXT = {
  noSnapshot:
    "No update from the PC yet. The PC publishes when it is on: a few minutes after you sign " +
    "in, then every hour, or with `coach update`.",
  otherSchema:
    "The PC sent its numbers in a newer format than this page knows. Reload the page; if that " +
    "does not help, deploy the journal app again.",
  gateTitle: "Check-in first",
  gateText:
    "Log your morning check-in before seeing today's scores, so your rating is not anchored " +
    "to the watch.",
  gateNote: "Show anyway counts as seeing Garmin's scores for this morning's check-in.",
  gateTotals: "Training totals stay visible: only today's watch scores wait for the check-in.",
  nightNotIn:
    "Last night's values are not in yet. They come with the first update after the watch has " +
    "synced.",
  checkInSaved: "Your check-in is saved either way.",
  pcOff: "The PC publishes only while it is on.",
  hrvStatus: (status) => `Garmin's HRV status: ${status} (an input, not ground truth).`,
  stressNote: "Stress is Garmin's own score: an input, not ground truth.",
  refereeAfterCheckIn: "Today's card appears after your check-in: it uses your answers.",
  refereeNoCard:
    "No card for today yet: the PC makes today's and tomorrow's cards each time it publishes.",
  refereeMade: (when) => `Made by the PC ${when}.`,
};

// --- dates ---------------------------------------------------------------------------------

export function localDate(date = new Date()) {
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

const dayNumber = (iso) => Date.parse(`${iso}T00:00:00Z`) / DAY_MS;

export const daysBetween = (from, to) => Math.round(dayNumber(to) - dayNumber(from));

export function addDays(iso, days) {
  return new Date((dayNumber(iso) + days) * DAY_MS).toISOString().slice(0, 10);
}

export function dayText(iso) {
  const day = new Date(`${iso}T00:00:00Z`);
  return `${WEEKDAYS[day.getUTCDay()]} ${day.getUTCDate()} ${MONTHS[day.getUTCMonth()]}`;
}

function dateText(iso) {
  const day = new Date(`${iso}T00:00:00Z`);
  return `${day.getUTCDate()} ${MONTHS[day.getUTCMonth()]}`;
}

export function ageText(days) {
  if (days === 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 0) return "after this phone's date";
  return `${days} days ago`;
}

function clockText(moment) {
  return `${String(moment.getHours()).padStart(2, "0")}:${String(moment.getMinutes()).padStart(2, "0")}`;
}

function sinceText(ms) {
  const minutes = Math.max(0, Math.round(ms / 60_000));
  if (minutes < 2) return "just now";
  if (minutes < 60) return `${minutes} minutes ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  return `${Math.round(hours / 24)} days ago`;
}

// --- pieces --------------------------------------------------------------------------------

function metricRow(metric) {
  return {
    label: metric.label,
    value: metric.text,
    aside: metric.score !== null ? `usual ${metric.usual_text}` : null,
    sub: metric.wording,
  };
}

function sessionRows(day) {
  const rows = day.sessions.map((session) => ({
    label: session.sport,
    value: [session.duration_text, session.distance_text, session.climb_text, `TRIMP ${session.trimp_text}`]
      .filter(Boolean)
      .join(" · "),
    // The session's own RPE (0–10), on a line under it; no line when none was logged.
    sub: session.session_rpe === null || session.session_rpe === undefined ? null : `Session RPE ${session.session_rpe} / 10`,
  }));
  rows.push({ label: "Load (TRIMP)", value: day.load_text });
  if (day.time_on_feet_text) rows.push({ label: "Time on feet", value: day.time_on_feet_text });
  return rows;
}

function sessionLines(day) {
  const lines = [];
  if (day.without_trimp) {
    lines.push(`${day.without_trimp} session${day.without_trimp === 1 ? "" : "s"} without TRIMP`);
  }
  if (day.note) lines.push(day.note);
  return lines;
}

function nightCard(night, phoneToday) {
  if (!night) {
    return { title: "Last night, from the watch", rows: [], lines: ["No sleep or HRV yet."] };
  }
  const age = daysBetween(night.date, phoneToday);
  const title =
    age === 0
      ? "Last night, from the watch"
      : `The night before ${dayText(night.date)} (${ageText(age)}), from the watch`;
  const lines = age > 0 ? [TEXT.nightNotIn] : [];
  if (night.garmin_hrv_status) lines.push(TEXT.hrvStatus(night.garmin_hrv_status));
  return { title, rows: night.metrics.map(metricRow), lines };
}

function wholeDayCard(block, phoneToday) {
  if (!block) return { title: "Yesterday, whole day", rows: [], lines: ["No resting HR or stress yet."] };
  const age = daysBetween(block.date, phoneToday);
  const title = age === 1 ? "Yesterday, whole day" : `${dayText(block.date)}, whole day (${ageText(age)})`;
  return { title, rows: block.metrics.map(metricRow), lines: [TEXT.stressNote] };
}

// What was present on a flagged day (D42). With nothing present there is nothing to show, as on
// the PC's page.
function contextCards(context) {
  const shown = context.filter((found) => found.rates.length || found.logged.length);
  return shown.map((found) => {
    const card = {
      title: `Also present on ${dayText(found.date)}, ${found.label} flagged`,
      rows: [],
      lines: [],
    };
    if (found.rates.length && found.too_few_days) {
      const names = found.rates.map((rate) => rate.label).join(", ");
      card.lines.push(`${names} (too few ${found.word} days to compare rates)`);
    } else if (found.rates.length) {
      card.rows.push({
        label: "Present that day",
        value: `on ${found.word} days (n=${found.flagged_days})`,
        aside: "on other days",
        header: true,
      });
      for (const rate of found.rates) {
        card.rows.push({ label: rate.label, value: rate.on_flagged, aside: rate.on_other });
      }
    }
    if (found.logged.length) card.lines.push(found.logged.join(", "));
    return card;
  });
}

function windowCard(window, phoneToday, sources) {
  const age = daysBetween(window.end, phoneToday);
  const title =
    age === 1
      ? "Last 7 full days, against your 28-day weekly average"
      : `7 days up to ${dayText(window.end)} (${ageText(age)}), against the 28-day weekly average`;
  if (!window.items.length) return { title, rows: [], lines: ["No training data yet."] };
  const rows = window.items.map((item) => ({
    label: item.label,
    value: item.text,
    aside: item.compare,
    sub: item.note,
  }));
  const lines = [];
  const workouts = sources.find((source) => source.source === "Workouts");
  if (workouts?.last_date && window.items.some((item) => item.key === "sets")) {
    const workoutAge = daysBetween(workouts.last_date, phoneToday);
    lines.push(`Workouts exported up to ${dateText(workouts.last_date)} (${ageText(workoutAge)}).`);
  }
  return { title, rows, lines };
}

// The referee's card for the phone's date (M9). Absent when the PC does not make cards; only
// after the check-in (or "Show anyway", then without one), since it uses the answers.
function refereeCard(snapshot, phoneToday, checkIn, shownAnyway) {
  if (!Array.isArray(snapshot.cards)) return null;
  const title = `Referee, ${dayText(phoneToday)}`;
  const plan = snapshot.cards.find((card) => card.date === phoneToday);
  if (!plan) return { title, waiting: false, sections: [], lines: [TEXT.refereeNoCard], footer: [] };
  if (!checkIn && !shownAnyway) {
    return { title, waiting: true, sections: [], lines: [TEXT.refereeAfterCheckIn], footer: [] };
  }
  const card = resolveCard(plan, checkIn ? checkIn.answers : null);
  const made = new Date(plan.made_at);
  const madeAge = daysBetween(localDate(made), phoneToday);
  const madeDay = madeAge === 0 ? "today" : madeAge === 1 ? "yesterday" : dayText(localDate(made));
  const strength = card.strength;
  return {
    title,
    waiting: false,
    sections: [
      { label: "Running", text: card.running.text, lines: card.running.heads_up ? [card.running.heads_up] : [] },
      { label: "Climbing", text: card.climbing, lines: [] },
      {
        label: "Strength",
        text: strength.text,
        lines: [
          ...strength.parts,
          ...(strength.leg_rule ? [strength.leg_rule] : []),
          ...(strength.micro ? [strength.micro] : []),
        ],
      },
    ],
    lines: [...card.info, TEXT.refereeMade(`${madeDay} ${clockText(made)}`)],
    footer: card.footer,
    resolved: card,
  };
}

function choiceText(questions, fieldId, code) {
  const field = questions?.forms?.morning?.fields?.find((f) => f.id === fieldId);
  return field?.options?.find((option) => option.code === code)?.text ?? code;
}

function checkInCard(entry, questions) {
  const a = entry.answers;
  const rows = [
    { label: "Recovery", value: `${a.recovery} / 10` },
    { label: "Sleep quality", value: `${a.sleep_quality} / 5` },
    { label: "Fatigue · soreness · life stress", value: `${a.fatigue} · ${a.soreness} · ${a.stress}` },
  ];
  const limits = [];
  if (a.illness && a.illness !== "none") limits.push(`illness: ${choiceText(questions, "illness", a.illness)}`);
  for (const [id, label] of [["injury_running", "running"], ["injury_strength", "strength"]]) {
    if (a[id] && a[id] !== "none") limits.push(`${label}: ${choiceText(questions, id, a[id])}`);
  }
  rows.push({ label: "Illness / injury", value: limits.length ? limits.join("; ") : "none" });
  if (a.yesterday_training) {
    rows.push({ label: "Yesterday's training", value: choiceText(questions, "yesterday_training", a.yesterday_training) });
  }
  return { title: "Your check-in", rows, lines: [] };
}

function dayLine(metric) {
  let text = `${metric.label} ${metric.text}`;
  if (metric.level && metric.level !== "none") text += ` ${metric.level}`;
  if (metric.partial) text += " (day not finished)";
  if (metric.sustained) text += ", 7-day trend sustained";
  return text;
}

function daysSection(days, phoneToday, hideToday) {
  const items = days
    .filter((day) => !(hideToday && day.date === phoneToday))
    .map((day) => {
      const age = daysBetween(day.date, phoneToday);
      const lines = [day.metrics.length ? day.metrics.map(dayLine).join(" · ") : "no data"];
      const levels = day.families.filter((family) => family.level !== "none");
      if (levels.length) {
        lines.push(`Levels: ${levels.map((f) => `${f.label} ${f.level}`).join(" · ")}`);
      }
      const when = age === 0 || age === 1 ? ` (${ageText(age)})` : "";
      return { title: `${dayText(day.date)}${when}`, lines };
    });
  return items.length ? { title: `Last ${days.length} days`, items } : null;
}

function hasWatchValues(snapshot, day) {
  if (snapshot.night?.date === day) return true;
  if (snapshot.unfinished?.date === day && snapshot.unfinished.metrics.length) return true;
  return snapshot.days.some((d) => d.date === day && d.metrics.some((m) => m.value !== null));
}

function dataLine(sources, phoneToday) {
  const parts = sources.map((source) => {
    if (!source.last_date) return `${source.source} none yet`;
    const age = daysBetween(source.last_date, phoneToday);
    return age === 0
      ? `${source.source} today`
      : `${source.source} ${dateText(source.last_date)} (${ageText(age)})`;
  });
  return parts.length ? `Data up to: ${parts.join(" · ")}` : null;
}

// --- the tab -------------------------------------------------------------------------------

// snapshot: what GET /api/snapshot returned (or null). phoneToday: YYYY-MM-DD. now: a Date.
// checkIn: this phone's morning entry for phoneToday, sent or queued (or null).
export function todayModel({ snapshot, phoneToday, now, checkIn = null, shownAnyway = false, questions = null }) {
  const model = {
    header: dayText(phoneToday),
    banner: null,
    notices: [],
    empty: null,
    dataLine: null,
    gate: null,
    referee: null,
    cards: [],
    days: null,
    footer: null,
  };
  if (!snapshot) {
    model.empty = TEXT.noSnapshot;
    if (checkIn) model.cards.push(checkInCard(checkIn, questions));
    return model;
  }
  if (snapshot.schema !== SCHEMA) {
    model.empty = TEXT.otherSchema;
    return model;
  }

  const yesterday = addDays(phoneToday, -1);
  const published = new Date(snapshot.published_at);
  const publishedDay = localDate(published);
  const age = daysBetween(publishedDay, phoneToday);
  const since = sinceText(now.getTime() - published.getTime());
  const when =
    age === 0 ? `today ${clockText(published)}` : age === 1 ? `yesterday ${clockText(published)}` : `${dayText(publishedDay)} ${clockText(published)}`;
  model.header = `${dayText(phoneToday)} · updated ${when}`;
  if (age > 0) {
    // That last night is not in yet is said once, on the night's own card.
    model.banner = `Last update: ${dayText(publishedDay)} at ${clockText(published)}, ${since}. ${TEXT.checkInSaved} ${TEXT.pcOff}`;
  } else if (now.getTime() - published.getTime() > STALE_HOURS * 3_600_000) {
    model.header += ` (${since})`;
  }
  model.notices = [...snapshot.problems];
  model.dataLine = dataLine(snapshot.sources, phoneToday);
  model.footer = snapshot.footer;

  const hidden = hasWatchValues(snapshot, phoneToday) && !checkIn && !shownAnyway;
  if (hidden) {
    model.gate = {
      title: TEXT.gateTitle,
      text: TEXT.gateText,
      actions: [
        { action: "check-in", label: "Go to check-in", primary: true },
        { action: "show-anyway", label: "Show anyway" },
      ],
      note: TEXT.gateNote,
      totals: TEXT.gateTotals,
    };
  }

  model.referee = refereeCard(snapshot, phoneToday, checkIn, shownAnyway);
  // The check-in-first box above already has the button; the card's own is for when it is not shown.
  if (model.referee) model.referee.checkInButton = model.referee.waiting && !model.gate;

  const todaySessions = snapshot.sessions.find((day) => day.date === phoneToday);
  const unfinished =
    !hidden && snapshot.unfinished.date === phoneToday ? snapshot.unfinished.metrics : [];
  const todayCard = todaySessions || unfinished.length
    ? {
        title: "Today so far",
        rows: [...(todaySessions ? sessionRows(todaySessions) : []), ...unfinished.map(metricRow)],
        lines: todaySessions ? sessionLines(todaySessions) : [],
      }
    : null;
  const yesterdaySessions = snapshot.sessions.find((day) => day.date === yesterday);

  if (todayCard && todaySessions) model.cards.push(todayCard);
  if (!hidden) {
    model.cards.push(nightCard(snapshot.night, phoneToday));
    model.cards.push(wholeDayCard(snapshot.whole_day, phoneToday));
  }
  if (checkIn) model.cards.push(checkInCard(checkIn, questions));
  if (!hidden) model.cards.push(...contextCards(snapshot.context));
  if (todayCard && !todaySessions) model.cards.push(todayCard);
  if (yesterdaySessions) {
    model.cards.push({
      title: "Yesterday's sessions",
      rows: sessionRows(yesterdaySessions),
      lines: sessionLines(yesterdaySessions),
    });
  }
  model.cards.push(windowCard(snapshot.window, phoneToday, snapshot.sources));
  model.days = daysSection(snapshot.days, phoneToday, hidden);
  return model;
}

// Every text the model shows, for the tests' wording checks.
export function modelTexts(model) {
  const texts = [model.header, model.banner, model.empty, model.dataLine, ...model.notices];
  if (model.gate) {
    texts.push(model.gate.title, model.gate.text, model.gate.note, model.gate.totals);
    texts.push(...model.gate.actions.map((action) => action.label));
  }
  if (model.referee) {
    texts.push(model.referee.title, ...model.referee.lines, ...model.referee.footer);
    for (const section of model.referee.sections) texts.push(section.label, section.text, ...section.lines);
  }
  for (const card of model.cards) {
    texts.push(card.title, ...card.lines);
    for (const row of card.rows) texts.push(row.label, row.value, row.aside, row.sub);
  }
  if (model.days) {
    texts.push(model.days.title);
    for (const item of model.days.items) texts.push(item.title, ...item.lines);
  }
  return texts.filter((text) => typeof text === "string" && text);
}
