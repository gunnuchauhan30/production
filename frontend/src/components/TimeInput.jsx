import { useEffect, useState } from "react";

const pad2 = (n) => String(n).padStart(2, "0");

// "17:05:00" or "17:05" -> "5:05 PM". Empty -> a dash.
export function fmtTime(t) {
  if (!t) return "\u2014";
  const [hh, mm] = String(t).split(":");
  const h = Number(hh);
  if (Number.isNaN(h) || mm == null) return String(t);
  return `${h % 12 || 12}:${mm.slice(0, 2)} ${h >= 12 ? "PM" : "AM"}`;
}

// End time for tables: marks a night shift that ended the next day.
export function fmtEndTime(start, end) {
  if (!end) return "\u2014";
  const next = start && String(end).slice(0, 5) < String(start).slice(0, 5);
  return next ? `${fmtTime(end)} (next day)` : fmtTime(end);
}

const to24 = (h12, m, ap) => {
  const h = Number(h12);
  const h24 = ap === "AM" ? (h === 12 ? 0 : h) : h === 12 ? 12 : h + 12;
  return `${pad2(h24)}:${pad2(Number(m))}`;
};

const fromValue = (value) => {
  const [hh, mm] = String(value || "").split(":");
  const h24 = Number(hh);
  if (!value || Number.isNaN(h24) || mm == null) return null;
  return { h12: h24 % 12 || 12, min: Number(mm.slice(0, 2)), ap: h24 >= 12 ? "PM" : "AM" };
};

// What was typed -> a time, or null when it is not a time.
//   "930"  "9:30"  "9.30"  "9"  "6 pm"  "6:15pm"  "21:30"  "0:30"
// ap is null when the person did not say AM/PM and it is not a 24-hour time (hour 1 to 12):
// then the box suggests it.
export function parseTyped(text) {
  let t = String(text || "").trim().toLowerCase().replace(/\s+/g, "");
  if (!t) return null;
  let ap = null;
  const m = t.match(/([ap])\.?m?\.?$/);
  if (m) {
    ap = m[1] === "a" ? "AM" : "PM";
    t = t.slice(0, m.index);
  }
  let h, min;
  if (/^\d{1,2}[:.]\d{1,2}$/.test(t)) [h, min] = t.split(/[:.]/).map(Number);
  else if (/^\d{1,2}$/.test(t)) [h, min] = [Number(t), 0];
  else if (/^\d{3,4}$/.test(t)) [h, min] = [Number(t.slice(0, -2)), Number(t.slice(-2))];
  else return null;
  if (min > 59 || h > 24 || (h === 24 && min !== 0)) return null;
  if (h === 24) h = 0;
  if (ap) {
    if (h < 1 || h > 12) return null;
    return { h12: h, min, ap };
  }
  if (h === 0 || h >= 13) return { h12: h % 12 || 12, min, ap: h >= 12 ? "PM" : "AM" }; // exact 24-hour time
  return { h12: h, min, ap: null };
}

// AM or PM for a time typed without it.
//  - End time: the one that makes the shortest entry after the Start (9 PM start, "8" -> 8 AM next morning).
//  - Start time: 7 to 11 -> AM; 12 and 1 to 6 -> PM.
export function suggestAp(h12, min, startValue) {
  if (startValue) {
    const s = Number(startValue.slice(0, 2)) * 60 + Number(startValue.slice(3, 5));
    const length = (ap) => {
      const d = (((h12 % 12) + (ap === "PM" ? 12 : 0)) * 60 + min - s + 1440) % 1440;
      return d === 0 ? 1440 : d;
    };
    return length("AM") <= length("PM") ? "AM" : "PM";
  }
  return h12 >= 7 && h12 <= 11 ? "AM" : "PM";
}

/**
 * Time box you type into. `value` / `onChange` use 24-hour "HH:MM".
 * Type 9:30 or 930 or 6 pm or 21:30: AM/PM is suggested for you, and you can flip it with one click.
 * Pass `suggestFrom` (the Start time) on the End box so the suggestion fits the shift.
 */
export default function TimeInput({ value, onChange, suggestFrom }) {
  const [text, setText] = useState(() => {
    const v = fromValue(value);
    return v ? `${v.h12}:${pad2(v.min)}` : "";
  });
  const [override, setOverride] = useState(() => fromValue(value)?.ap || null);

  const parsed = parseTyped(text);
  const ap = parsed ? override || parsed.ap || suggestAp(parsed.h12, parsed.min, suggestFrom) : null;
  const suggested = !!parsed && !override && !parsed.ap;
  const composed = parsed ? to24(parsed.h12, parsed.min, ap) : "";

  // The form was cleared or set from outside (for example after saving): follow it.
  useEffect(() => {
    if ((value || "") !== composed) {
      const v = fromValue(value);
      setText(v ? `${v.h12}:${pad2(v.min)}` : "");
      setOverride(v ? v.ap : null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  // The Start time changed: re-suggest AM/PM for an End time that was not fixed by hand.
  useEffect(() => {
    // Only when there is a value to adjust. An empty value means the form was just cleared.
    if (value && parsed && composed !== value) onChange(composed);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [suggestFrom]);

  const typed = (e) => {
    const t = e.target.value;
    setText(t);
    setOverride(null);
    const p = parseTyped(t);
    onChange(p ? to24(p.h12, p.min, p.ap || suggestAp(p.h12, p.min, suggestFrom)) : "");
  };

  const flip = (choice) => {
    setOverride(choice);
    if (parsed) onChange(to24(parsed.h12, parsed.min, choice));
  };

  return (
    <div>
      <input
        className="input"
        type="text"
        inputMode="text"
        autoComplete="off"
        placeholder="e.g. 9:30 or 930 or 6 pm"
        value={text}
        onChange={typed}
      />
      {parsed && (
        <div className="flex items-center gap-2 mt-1">
          <span className="text-sm font-semibold">
            {parsed.h12}:{pad2(parsed.min)} {ap}
          </span>
          {["AM", "PM"].map((choice) => (
            <button
              key={choice}
              type="button"
              className={`text-xs px-2 py-0.5 rounded border ${ap === choice ? "bg-orange-500 text-white border-orange-500" : "border-black/20"}`}
              onClick={() => flip(choice)}
            >
              {choice}
            </button>
          ))}
          {suggested && <span className="text-[11px] text-ink-soft">suggested</span>}
        </div>
      )}
      {text.trim() && !parsed && <div className="text-[11px] text-danger mt-1">Type a time like 9:30, 930, 6 pm or 21:30</div>}
    </div>
  );
}
