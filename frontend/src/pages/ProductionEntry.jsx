import { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import Layout from "../components/Layout";
import TimeInput, { fmtTime } from "../components/TimeInput";
import api from "../api/client";

const LINES = ["Tube", "Fabrication", "Press Shop"];

const fmtD = (iso) => {
  if (!iso) return "";
  const [y, m, d] = String(iso).slice(0, 10).split("-");
  return `${d}/${m}/${y}`;
};
const qn = (v) => (v == null ? "\u2014" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 }));

// FIFO: cards of the right material first, then the oldest card first.
const fifoSort = (a, b) => {
  const rank = (c) => (c.matches === true ? 0 : c.matches == null ? 1 : 2);
  return (
    rank(a) - rank(b) ||
    String(a.issue_date || "9999").localeCompare(String(b.issue_date || "9999")) ||
    Number(a.first_issue_id || 0) - Number(b.first_issue_id || 0)
  );
};

// Reference only, shown on the form -- matches the router's PLANNED_BREAKS exactly.
const PLANNED_BREAKDOWN = [
  { time: "9:00 AM – 9:10 AM", label: "Morning Setup" },
  { time: "1:00 PM – 1:30 PM", label: "Lunch" },
  { time: "3:30 PM – 3:40 PM", label: "Tea Break" },
  { time: "6:30 PM – 6:40 PM", label: "Tea Break" },
];

const todayStr = () => new Date().toISOString().slice(0, 10);

const emptyForm = {
  line: "",
  part_number: "",
  bom_item_name: "",
  job_card_no: "",
  entry_date: todayStr(),
  machine_no: "",
  operation_name: "",
  operator_name: "",
  start_time: "",
  end_time: "",
  planned_qty: "",
  produced_qty: "",
  ok_qty: "",
  ng_qty: "",
  rejection_reason: "",
  unplanned_down_time_min: "",
  down_time_reason: "",
};

const partLabel = (p) => (p.part_name ? `${p.part_name} ${p.part_number}` : p.part_number);
const pct = (v) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);

export default function ProductionEntry() {
  const [parts, setParts] = useState([]);
  const [items, setItems] = useState([]);
  const [notice, setNotice] = useState("");           // green confirmation after a save
  const [warn, setWarn] = useState("");               // orange warning after a save
  const [storeCards, setStoreCards] = useState([]);   // open Job Cards (pending > 0) from the Store, oldest first
  const [cardInfo, setCardInfo] = useState(null);       // the card typed in the box: issued / used / pending
  const [switchNote, setSwitchNote] = useState("");
  const [cardsVersion, setCardsVersion] = useState(0); // bumped after each save to refresh used / pending
  const prevCards = useRef([]);
  const [operations, setOperations] = useState([]);
  const [form, setForm] = useState(emptyForm);
  const [entries, setEntries] = useState([]);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  const loadEntries = async () => {
    const res = await api.get("/production-log/entries", { params: { line: "All" } });
    setEntries(res.data);
  };

  useEffect(() => {
    api.get("/master-data/parts").then((r) => setParts(r.data));
    loadEntries();
  }, []);

  // Open Job Cards, oldest first. A card that is fully used is left out. When the part and item are chosen,
  // cards of the right material come first and the oldest one is picked for you.
  useEffect(() => {
    let alive = true;
    const params = { limit: 1000, only_open: true };
    if (form.part_number && form.bom_item_name) {
      params.part_number = form.part_number;
      params.item_name = form.bom_item_name;
    }
    // Room is counted for the chosen operation: a card used up at Stamping still has room for Knurling.
    if (form.operation_name) params.operation_name = form.operation_name;
    api
      .get("/store/job-cards", { params })
      .then((r) => {
        if (!alive) return;
        const cards = (r.data.cards || []).sort(fifoSort);
        const prev = prevCards.current;
        prevCards.current = cards;
        setStoreCards(cards);
        const first = cards.find((c) => c.matches === true);
        setForm((f) => {
          const cur = f.job_card_no.trim().toLowerCase();
          const was = prev.some((c) => c.job_card_no.toLowerCase() === cur);
          const still = cards.some((c) => c.job_card_no.toLowerCase() === cur);
          if (first && !cur) return { ...f, job_card_no: first.job_card_no };
          if (first && cur && was && !still) {
            setSwitchNote(`Job Card ${f.job_card_no} has nothing pending for this operation. Now using the next card ${first.job_card_no} (pending ${qn(first.op_pending_qty ?? first.pending_qty)}).`);
            return { ...f, job_card_no: first.job_card_no };
          }
          return f;
        });
      })
      .catch(() => alive && setStoreCards([]));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [form.part_number, form.bom_item_name, form.operation_name, cardsVersion]);

  // Details of the card that is in the box (also when it is fully used and no longer in the list).
  useEffect(() => {
    const jc = form.job_card_no.trim();
    if (!jc) {
      setCardInfo(null);
      return undefined;
    }
    let alive = true;
    const t = setTimeout(() => {
      api
        .get("/store/job-cards", {
          params: {
            q: jc,
            limit: 20,
            ...(form.operation_name ? { operation_name: form.operation_name } : {}),
            ...(form.operation_name && form.bom_item_name ? { item_name: form.bom_item_name } : {}),
          },
        })
        .then((r) => {
          if (!alive) return;
          const hit = (r.data.cards || []).find((c) => c.job_card_no.toLowerCase() === jc.toLowerCase());
          setCardInfo(hit ? { found: true, ...hit } : { found: false });
        })
        .catch(() => alive && setCardInfo(null));
    }, 300);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [form.job_card_no, form.operation_name, form.bom_item_name, cardsVersion]);

  const handleChange = (e) => setForm({ ...form, [e.target.name]: e.target.value });

  const handlePartChange = async (e) => {
    const partNumber = e.target.value;
    setForm({ ...form, part_number: partNumber, bom_item_name: "", operation_name: "", job_card_no: "" });
    setOperations([]);
    if (!partNumber) return setItems([]);
    try {
      const res = await api.get(`/production-log/parts/${encodeURIComponent(partNumber)}/items`);
      setItems(res.data);
    } catch {
      setItems([]);
    }
  };

  const handleItemChange = async (e) => {
    const itemName = e.target.value;
    setForm({ ...form, bom_item_name: itemName, operation_name: "" });
    if (!form.part_number) return setOperations([]);
    try {
      const res = await api.get(`/production-log/parts/${encodeURIComponent(form.part_number)}/operations`, {
        params: itemName ? { item_name: itemName } : {},
      });
      setOperations(res.data);
    } catch {
      setOperations([]);
    }
  };

  // Night shifts: an End earlier than the Start means the next day. Warn when the length looks like an AM/PM slip.
  const toMin = (t) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3, 5));
  let timeNote = null;
  if (form.start_time && form.end_time) {
    const s = toMin(form.start_time);
    const e = toMin(form.end_time);
    if (e === s) {
      timeNote = { bad: true, text: "Start and End are the same time, so Total, Availability, Performance and OEE will stay blank." };
    } else {
      const mins = e > s ? e - s : e + 1440 - s;
      const dur = `${Math.floor(mins / 60)} h ${mins % 60} min`;
      if (mins > 16 * 60) {
        timeNote = { bad: true, text: `This entry is ${dur} long (${fmtTime(form.start_time)} to ${fmtTime(form.end_time)}). Check AM/PM.` };
      } else if (e < s) {
        timeNote = { bad: false, text: `Night shift: ends the next day at ${fmtTime(form.end_time)}. Total time ${dur}.` };
      }
    }
  }

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");
    setNotice("");
    setWarn("");
    if (!form.start_time || !form.end_time) {
      setError("Pick the Start and End time: hour, minute and AM/PM.");
      return;
    }
    setSaving(true);
    try {
      const payload = {
        line: form.line,
        part_number: form.part_number,
        bom_item_name: form.bom_item_name || null,
        job_card_no: form.job_card_no.trim() || null,
        entry_date: form.entry_date,
        machine_no: form.machine_no || null,
        operation_name: form.operation_name,
        operator_name: form.operator_name || null,
        start_time: form.start_time || null,
        end_time: form.end_time || null,
        planned_qty: form.planned_qty === "" ? null : Number(form.planned_qty),
        produced_qty: form.produced_qty === "" ? null : Number(form.produced_qty),
        ok_qty: form.ok_qty === "" ? null : Number(form.ok_qty),
        ng_qty: form.ng_qty === "" ? null : Number(form.ng_qty),
        rejection_reason: form.rejection_reason.trim() || null,
        unplanned_down_time_min: form.unplanned_down_time_min === "" ? null : Number(form.unplanned_down_time_min),
        down_time_reason: form.down_time_reason.trim() || null,
      };
      const res = await api.post("/production-log/entries", payload);
      const saved = res.data || {};
      if (payload.job_card_no && !saved.job_card_no) {
        // The server did not keep the Job Card No: it is running an older version.
        setError("The entry was saved, but its Job Card No. was NOT stored. The server needs the latest update. Tell the person who maintains the software.");
      } else {
        const allocs = saved.job_card_allocations || [];
        const unalloc = Number(saved.job_card_unallocated || 0);
        const same = allocs.length === 1 && allocs[0].job_card_no.toLowerCase() === (saved.job_card_no || "").toLowerCase();
        if (!saved.job_card_no) setNotice("Saved (no Job Card attached).");
        else if (allocs.length === 0 || same) setNotice(`Saved. Attached to Job Card ${saved.job_card_no}.`);
        else setNotice(`Saved. ${saved.job_card_no} did not have room for all of it, so it was shared: ${allocs.map((a) => `${a.job_card_no} ${qn(a.qty)}`).join(" + ")}.`);
        if (unalloc > 0) {
          setWarn(`${qn(unalloc)} pieces fit on no open Job Card of this material, so they are not counted on any card. Check the cards in the Store.`);
        }
      }
      setForm({ ...emptyForm, line: form.line, part_number: form.part_number, bom_item_name: form.bom_item_name, job_card_no: form.job_card_no });
      setSwitchNote("");
      setCardsVersion((v) => v + 1);
      await loadEntries();
    } catch (err) {
      setError(err.response?.data?.detail || "Could not save the entry.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Layout>
      <h1 className="text-xl font-semibold mb-1">Production Logs</h1>
      <p className="text-sm text-ink-soft mb-5">Log what happened on the shop floor — fixed breaks are deducted automatically; only add Unplanned Breakdown if something extra stopped the machine.</p>

      <motion.form onSubmit={handleSubmit} className="card mb-6" initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }}>
        <div className="text-sm font-semibold mb-3">New Entry</div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <div>
            <label className="label">Line</label>
            <select name="line" className="input" value={form.line} onChange={handleChange} required>
              <option value="">Select…</option>
              {LINES.map((l) => (
                <option key={l} value={l}>
                  {l}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label">Part Number</label>
            <select name="part_number" className="input" value={form.part_number} onChange={handlePartChange} required>
              <option value="">Select…</option>
              {parts.map((p) => (
                <option key={p.part_number} value={p.part_number}>
                  {partLabel(p)}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label">Job Card No. (optional)</label>
            <input
              name="job_card_no"
              className="input"
              list="job-card-suggestions"
              placeholder="Pick from Store list or type"
              maxLength={50}
              autoComplete="off"
              value={form.job_card_no}
              onChange={(e) => {
                setSwitchNote("");
                handleChange(e);
              }}
            />
            <datalist id="job-card-suggestions">
              {storeCards.map((c) => (
                <option key={c.job_card_no} value={c.job_card_no}>
                  {[
                    fmtD(c.issue_date),
                    c.material,
                    `pending ${qn(c.op_pending_qty ?? c.pending_qty)} of ${qn(c.issued_qty)}`,
                    c.matches === false ? "other material" : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </option>
              ))}
            </datalist>
            {switchNote && <div className="text-[11px] text-orange-600 mt-1">{switchNote}</div>}
            {cardInfo && cardInfo.found && (() => {
              const used = cardInfo.op_pending_qty != null ? cardInfo.op_used_qty : cardInfo.used_qty;
              const pending = cardInfo.op_pending_qty ?? cardInfo.pending_qty;
              const done = Number(pending) <= 0;
              const next = storeCards.find((c) => c.job_card_no.toLowerCase() !== cardInfo.job_card_no.toLowerCase());
              return (
                <div className={`text-[11px] mt-1 ${done ? "text-danger" : "text-ink-soft"}`}>
                  {fmtD(cardInfo.issue_date)} · issued {qn(cardInfo.issued_qty)} · used {qn(used)} · pending {qn(pending)}
                  {cardInfo.op_pending_qty != null ? " (for this operation)" : ""}
                  {done
                    ? next
                      ? ` — nothing left. A saved entry will go to the next card: ${next.job_card_no} (pending ${qn(next.op_pending_qty ?? next.pending_qty)})`
                      : " — nothing left on this card"
                    : ""}
                </div>
              );
            })()}
            {cardInfo && !cardInfo.found && <div className="text-[11px] text-ink-soft mt-1">Not a Store Job Card (typed by hand).</div>}
          </div>
          <div>
            <label className="label">Item</label>
            <select name="bom_item_name" className="input" value={form.bom_item_name} onChange={handleItemChange} disabled={!form.part_number}>
              <option value="">{form.part_number ? (items.length ? "Select…" : "No items in Master Data") : "Pick a part first"}</option>
              {items.map((it) => (
                <option key={it} value={it}>
                  {it}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label">Date</label>
            <input name="entry_date" type="date" className="input" value={form.entry_date} onChange={handleChange} required />
          </div>
          <div>
            <label className="label">Operation Name</label>
            <select name="operation_name" className="input" value={form.operation_name} onChange={handleChange} required disabled={!form.part_number}>
              <option value="">{form.part_number ? "Select…" : "Pick a part first"}</option>
              {operations.map((op) => (
                <option key={op} value={op}>
                  {op}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label">Machine No.</label>
            <input name="machine_no" className="input" placeholder="Type machine no." value={form.machine_no} onChange={handleChange} />
          </div>
          <div>
            <label className="label">Operator Name</label>
            <input name="operator_name" className="input" value={form.operator_name} onChange={handleChange} />
          </div>
          <div>
            <label className="label">Operation Start Time</label>
            <TimeInput value={form.start_time} onChange={(v) => setForm((f) => ({ ...f, start_time: v }))} />
          </div>
          <div>
            <label className="label">Operation End Time</label>
            <TimeInput value={form.end_time} suggestFrom={form.start_time} onChange={(v) => setForm((f) => ({ ...f, end_time: v }))} />
          </div>
          <div>
            <label className="label">Planned Qty</label>
            <input name="planned_qty" type="number" className="input" value={form.planned_qty} onChange={handleChange} />
          </div>
          <div>
            <label className="label">Produced Qty</label>
            <input name="produced_qty" type="number" className="input" value={form.produced_qty} onChange={handleChange} />
          </div>
          <div>
            <label className="label">OK Qty</label>
            <input name="ok_qty" type="number" className="input" value={form.ok_qty} onChange={handleChange} />
          </div>
          <div>
            <label className="label">NG Qty</label>
            <input name="ng_qty" type="number" className="input" value={form.ng_qty} onChange={handleChange} />
          </div>
          <div>
            <label className="label">Reason for Rejection</label>
            <input
              name="rejection_reason"
              className="input"
              placeholder="Type the reason (optional)"
              maxLength={150}
              autoComplete="off"
              value={form.rejection_reason}
              onChange={handleChange}
            />
          </div>
          <div>
            <label className="label">Unplanned Breakdown (min)</label>
            <input name="unplanned_down_time_min" type="number" className="input" placeholder="e.g. 20" value={form.unplanned_down_time_min} onChange={handleChange} />
          </div>
          <div>
            <label className="label">Down Time Reason</label>
            <input
              name="down_time_reason"
              className="input"
              placeholder="Type the reason (optional)"
              maxLength={150}
              autoComplete="off"
              value={form.down_time_reason}
              onChange={handleChange}
            />
          </div>
        </div>

        <div className="mt-4 border rounded-lg p-3 bg-black/5">
          <div className="text-xs font-semibold mb-2">Planned Breakdown (fixed — subtracted automatically from Start/End Time, don't enter it yourself)</div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs text-ink-soft">
            {PLANNED_BREAKDOWN.map((b, i) => (
              <div key={i}>
                <span className="font-medium text-ink">{b.time}</span> — {b.label}
              </div>
            ))}
          </div>
        </div>

        {timeNote && <div className={`text-sm mt-3 ${timeNote.bad ? "text-danger" : "text-ink-soft"}`}>{timeNote.text}</div>}
        {error && <div className="text-sm text-danger mt-3">{error}</div>}
        {notice && !error && <div className="text-sm text-success mt-3">{notice}</div>}
        {warn && <div className="text-sm text-orange-600 mt-1">{warn}</div>}
        <button type="submit" disabled={saving} className="btn-primary mt-4">
          {saving ? "Saving…" : "Save Entry"}
        </button>
      </motion.form>

      <div className="card">
        <div className="text-sm font-semibold mb-3">Recent Entries</div>
        <table className="table-base text-xs">
          <thead>
            <tr>
              <th>Date</th>
              <th>Line</th>
              <th>Part</th>
              <th>Job Card</th>
              <th>Item</th>
              <th>Operation</th>
              <th>Machine No.</th>
              <th>Operator</th>
              <th>Total (min)</th>
              <th>Down (min)</th>
              <th>Planned</th>
              <th>Produced</th>
              <th>OK</th>
              <th>NG</th>
              <th>Rejection Reason</th>
              <th>OEE</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.id}>
                <td>{e.entry_date}</td>
                <td>{e.line}</td>
                <td>{e.part_number}</td>
                <td>{e.job_card_no || "—"}</td>
                <td>{e.bom_item_name || "—"}</td>
                <td>{e.operation_name}</td>
                <td>{e.machine_no || "—"}</td>
                <td>{e.operator_name || "—"}</td>
                <td>{e.total_time_min ?? "—"}</td>
                <td>{e.down_time_min ?? "—"}</td>
                <td>{e.planned_qty ?? "—"}</td>
                <td>{e.produced_qty ?? "—"}</td>
                <td>{e.ok_qty ?? "—"}</td>
                <td>{e.ng_qty ?? "—"}</td>
                <td>{e.rejection_reason || "—"}</td>
                <td>{pct(e.oee)}</td>
              </tr>
            ))}
            {entries.length === 0 && (
              <tr>
                <td colSpan={16} className="text-center text-ink-soft py-4">
                  No entries yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </Layout>
  );
}
