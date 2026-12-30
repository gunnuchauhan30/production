"""
Tool Monitoring  -  the "TOOL LIFE MONITORING SHEET" (Doc. No. PRD/F/03), kept by the system.

  Each tool has a decided life ("Till Today life"). The day-wise production quantity of the sheet is taken
  from Production Logs automatically: an entry counts for a tool when it matches the tool's rule
        parts     (e.g. J1A, J1C1, J1C5)      empty = any part
        operation (e.g. Knurling)             empty = any operation
        machines  (e.g. BM01)                 empty = any machine
  (all that are filled must match). An entry that names the tool directly also counts.
  Nothing has to be typed twice by the operators.

  Two numbers, as on the paper sheet and a little more:
    * Remaining Life (sheet)  = decided life - quantity of the month shown        (exactly the paper sheet)
    * Since last change       = what the tool has done since it was last changed / reground. A maintenance
                                record with "reset counter" starts it again from 0. Alerts use this one.

Tables (created at start): tools, tool_maintenance, tool_moves, and the optional production_log_entries.tool_code.
Nothing existing is changed.
"""
import calendar
import functools
from datetime import date
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import engine, get_db

MANAGE_ROLES = {"admin", "planning", "production"}                  # add / edit tools
FLOOR_ROLES = MANAGE_ROLES | {"operation", "qa"}                    # record maintenance, move a tool
KINDS = ("Regrind", "Repair", "Replace", "Inspection", "Other")


def ensure_tool_tables() -> None:
    """Creates the tool tables on first start. Safe to run every time."""
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS tools (
                    id               SERIAL PRIMARY KEY,
                    tool_code        VARCHAR(50)  NOT NULL,
                    name             VARCHAR(150) NOT NULL,
                    tool_type        VARCHAR(50),
                    area             VARCHAR(100),
                    group_name       VARCHAR(200),
                    parts            TEXT,
                    op_match         VARCHAR(100),
                    machines         TEXT,
                    life_limit       INTEGER NOT NULL CHECK (life_limit > 0),
                    warn_percent     INTEGER NOT NULL DEFAULT 90,
                    base_count       NUMERIC(14,0) NOT NULL DEFAULT 0,
                    reset_entry_id   INTEGER NOT NULL DEFAULT 0,
                    status           VARCHAR(20) NOT NULL DEFAULT 'active',
                    current_machine  VARCHAR(100),
                    current_operator VARCHAR(100),
                    moved_at         TIMESTAMP,
                    remarks          VARCHAR(255),
                    created_by       VARCHAR(100),
                    created_at       TIMESTAMP DEFAULT now()
                )
            """))
            for col in ("area VARCHAR(100)", "group_name VARCHAR(200)", "parts TEXT", "op_match VARCHAR(100)", "machines TEXT"):
                conn.execute(text(f"ALTER TABLE tools ADD COLUMN IF NOT EXISTS {col}"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_tools_code ON tools (upper(trim(tool_code)))"))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS tool_maintenance (
                    id                   SERIAL PRIMARY KEY,
                    tool_id              INTEGER NOT NULL REFERENCES tools(id) ON DELETE CASCADE,
                    done_on              DATE NOT NULL,
                    kind                 VARCHAR(30) NOT NULL,
                    notes                VARCHAR(500),
                    done_by              VARCHAR(100),
                    count_at_maintenance NUMERIC(14,0),
                    reset_counter        BOOLEAN NOT NULL DEFAULT true,
                    created_by           VARCHAR(100),
                    created_at           TIMESTAMP DEFAULT now()
                )
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS tool_moves (
                    id            SERIAL PRIMARY KEY,
                    tool_id       INTEGER NOT NULL REFERENCES tools(id) ON DELETE CASCADE,
                    machine_no    VARCHAR(100),
                    operator_name VARCHAR(100),
                    note          VARCHAR(255),
                    auto          BOOLEAN NOT NULL DEFAULT false,
                    moved_by      VARCHAR(100),
                    moved_at      TIMESTAMP DEFAULT now()
                )
            """))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tool_maint_tool ON tool_maintenance (tool_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tool_moves_tool ON tool_moves (tool_id)"))
            conn.execute(text("ALTER TABLE production_log_entries ADD COLUMN IF NOT EXISTS tool_code VARCHAR(50)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_prod_log_tool ON production_log_entries (upper(trim(tool_code)))"))
    except Exception as exc:  # never stop the app from starting
        print(f"[tools] could not create the tool tables: {exc}")


router = APIRouter(prefix="/tools", tags=["tools"], on_startup=[ensure_tool_tables])


def _json_errors(fn):
    """Turns an unexpected crash into a message the page can show, instead of a bare 500."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{fn.__name__} failed: {type(exc).__name__}: {str(exc)[:200]}")
    return wrapper


def _role(user) -> str:
    return str(getattr(user.role, "value", user.role))


def _need(user, allowed: set, what: str) -> None:
    if _role(user) not in allowed:
        raise HTTPException(status_code=403, detail=f"Your role cannot {what}")


def _who(user) -> str:
    return getattr(user, "full_name", None) or user.username


def _clean(v: Optional[str], n: int = 255) -> Optional[str]:
    return (v or "").strip()[:n] or None


# ---------------------------------------------------------------------------
# Which Production Log entries belong to a tool
# ---------------------------------------------------------------------------
# e = a production_log_entries row, t = a tools row. An entry counts for a tool when it names the tool, or
# when it matches every part of the tool's rule that is filled in (parts, operation, machines).
_MATCH = """(
    (e.tool_code IS NOT NULL AND upper(trim(e.tool_code)) = upper(trim(t.tool_code)))
    OR ((coalesce(t.parts, '') <> '' OR coalesce(t.op_match, '') <> '' OR coalesce(t.machines, '') <> '')
        AND (coalesce(t.parts, '') = '' OR upper(trim(e.part_number)) IN
               (SELECT trim(x) FROM unnest(string_to_array(upper(t.parts), ',')) AS x))
        AND (coalesce(t.op_match, '') = '' OR e.operation_name ILIKE '%' || t.op_match || '%')
        AND (coalesce(t.machines, '') = '' OR upper(trim(e.machine_no)) IN
               (SELECT trim(x) FROM unnest(string_to_array(upper(t.machines), ',')) AS x)))
)"""

# The same rule for an entry that is only being saved (values given as :part :op :machine :tool).
_MATCH_ENTRY = """(
    (CAST(:tool AS TEXT) IS NOT NULL AND upper(trim(CAST(:tool AS TEXT))) = upper(trim(t.tool_code)))
    OR ((coalesce(t.parts, '') <> '' OR coalesce(t.op_match, '') <> '' OR coalesce(t.machines, '') <> '')
        AND (coalesce(t.parts, '') = '' OR upper(trim(CAST(:part AS TEXT))) IN
               (SELECT trim(x) FROM unnest(string_to_array(upper(t.parts), ',')) AS x))
        AND (coalesce(t.op_match, '') = '' OR CAST(:op AS TEXT) ILIKE '%' || t.op_match || '%')
        AND (coalesce(t.machines, '') = '' OR upper(trim(CAST(:machine AS TEXT))) IN
               (SELECT trim(x) FROM unnest(string_to_array(upper(t.machines), ',')) AS x)))
)"""

_SELECT = f"""
    SELECT t.*,
           COALESCE((SELECT sum(e.produced_qty) FROM production_log_entries e
                      WHERE {_MATCH} AND e.id > t.reset_entry_id), 0) AS used_since,
           (SELECT max(m.done_on) FROM tool_maintenance m WHERE m.tool_id = t.id) AS last_maintenance_on
    FROM tools t
"""


def _split(csv: Optional[str]) -> List[str]:
    return [p.strip() for p in (csv or "").split(",") if p.strip()]


def _join(items: Optional[List[str]]) -> Optional[str]:
    cleaned = [str(i).strip() for i in (items or []) if str(i).strip()]
    return ", ".join(cleaned)[:2000] or None


def _state(t: dict) -> str:
    """retired | in_maintenance | overdue | due_soon | ok   (judged on 'since last change')"""
    if t["status"] == "retired":
        return "retired"
    if t["status"] == "in_maintenance":
        return "in_maintenance"
    used, limit = t["used_total"], t["life_limit"]
    if used >= limit:
        return "overdue"
    if used * 100 >= limit * t["warn_percent"]:
        return "due_soon"
    return "ok"


def _shape(row) -> dict:
    t = dict(row)
    t["base_count"] = float(t["base_count"] or 0)
    t["used_since"] = float(t["used_since"] or 0)
    t["used_total"] = t["base_count"] + t["used_since"]
    t["percent"] = round(t["used_total"] * 100 / t["life_limit"], 1)
    t["remaining"] = max(t["life_limit"] - t["used_total"], 0)
    t["state"] = _state(t)
    t["parts_list"] = _split(t.get("parts"))
    t["machines_list"] = _split(t.get("machines"))
    return t


_ORDER = {"overdue": 0, "due_soon": 1, "in_maintenance": 2, "ok": 3, "retired": 4}


def _last_use(db: Session) -> dict:
    """The latest Production Log entry of every tool: which machine / operator, and when."""
    rows = db.execute(text(f"""
        SELECT DISTINCT ON (t.id) t.id AS tool_id, e.entry_date, e.machine_no, e.operator_name, e.created_at
        FROM tools t JOIN production_log_entries e ON {_MATCH}
        ORDER BY t.id, e.id DESC
    """)).mappings().all()
    return {r["tool_id"]: dict(r) for r in rows}


def _where_now(t: dict, last: Optional[dict]) -> dict:
    """Machine / operator of the tool: the latest of 'moved by hand' and 'last Production Log entry'."""
    manual = t.get("moved_at")
    if manual and (not last or not last.get("created_at") or manual > last["created_at"]):
        return {"machine": t.get("current_machine"), "operator": t.get("current_operator"), "source": "moved", "when": str(manual)[:10]}
    if last:
        return {"machine": last.get("machine_no"), "operator": last.get("operator_name"), "source": "last used", "when": str(last.get("entry_date"))}
    return {"machine": t.get("current_machine"), "operator": t.get("current_operator"), "source": None, "when": None}


def _alert_view(t: dict) -> dict:
    return {"id": t["id"], "tool_code": t["tool_code"], "name": t["name"], "group_name": t.get("group_name"),
            "state": t["state"], "percent": t["percent"], "used": t["used_total"], "limit": t["life_limit"]}


def alerts_for_entry(db: Session, part: Optional[str], op: Optional[str], machine: Optional[str], tool_code: Optional[str]) -> List[dict]:
    """After an entry is saved: tools it counted for that are close to, or past, the end of their life."""
    ids = [r[0] for r in db.execute(text(f"SELECT t.id FROM tools t WHERE t.status <> 'retired' AND {_MATCH_ENTRY}"),
                                    {"part": part, "op": op, "machine": machine, "tool": tool_code})]
    out = []
    for tid in ids:
        row = db.execute(text(_SELECT + " WHERE t.id = :id"), {"id": tid}).mappings().first()
        if row:
            t = _shape(row)
            if t["state"] in ("overdue", "due_soon", "in_maintenance"):
                out.append(_alert_view(t))
    return out


def check_tool_for_entry(db: Session, tool_code: str) -> str:
    """When an entry names a tool directly. Returns the code as stored."""
    row = db.execute(text("SELECT tool_code, status FROM tools WHERE upper(trim(tool_code)) = upper(trim(:c))"),
                     {"c": tool_code}).mappings().first()
    if not row:
        raise HTTPException(status_code=400, detail=f"Tool {tool_code} is not in Tool Monitoring. Add it there first.")
    if row["status"] == "retired":
        raise HTTPException(status_code=400, detail=f"Tool {row['tool_code']} is retired and cannot be used.")
    return row["tool_code"]


# ---------------------------------------------------------------------------
# The tool types of the sheet's legend (decided life, in Nos.) and the tools of the current sheet
# ---------------------------------------------------------------------------
FORM = {"title": "TOOL LIFE MONITORING SHEET", "doc_no": "PRD/F/03", "rev_no": "00",
        "org_date": "01.01.2019", "eff_date": "10.01.2019"}

TYPES = [  # code, name, decided life, operation word that usually goes with it
    ("KT", "Knurling Tool", 5000, "Knurling"), ("TH", "Tool Holder", 100000, ""), ("JC", "Collet", 40000, ""),
    ("TP", "Tool Pin", 9800, ""), ("SR", "Supporting Roller", 500000, ""), ("DR", "Drill", 10000, "Drill"),
    ("FB", "Fixture Bush", 15000, ""), ("BBR", "Ball Bearing Roller", 30000, ""), ("DC", "Drill Chuck", 100000, ""),
    ("DK", "Drill Collet", 50000, ""), ("R", "Roller (Radius)", 80000, "Bending"), ("CD", "Clamping Die", 60000, "Bending"),
    ("PD", "Pr. Die (Sleeve)", 80000, "Bending"), ("CC", "CNC Collet", 80000, "Bending"), ("CW", "Cutting Wheel", 600, "Cutting"),
    ("MC", "Milling Cutter", 5000, ""), ("CT", "Chamfer Tool", 2500, "Chamfer"),
    ("GB", "Grinding Belt (.120)", 80, "Grinding"), ("GB", "Grinding Belt (120)", 500, "Grinding"),
    ("GB", "Grinding Belt (220)", 300, "Grinding"), ("GB", "Grinding Belt (320)", 500, "Grinding"),
    ("GD", "Grinding Disc", 800, "Grinding"), ("GW", "Grinding Wheel", 1000, "Grinding"),
    ("BW", "Buffing Wheel (220)", 450, "Buffing"), ("BW", "Buffing Wheel (320)", 800, "Buffing"), ("M", "Mandrel", 15000, ""),
]

_KT, _CNC = "Knurling Tool (KT)", "CNC BENDING"
SHEET_TOOLS = [  # code, tool coding, type, M/C name, parts, operation, machines, decided life
    ("1H-KT-J1A", "KNURLING TOOL", _KT, "HANDLE BAR -J1A/ J1C1/J1C5", ["J1A", "J1C1", "J1C5"], "Knurling", [], 5000),
    ("2H-KT-U349C", "KNURLING TOOL", _KT, "HANDLE BAR U349-C/ U143/N360", ["U-349C", "U143", "N360"], "Knurling", [], 7000),
    ("3H-KT-J1D1", "KNURLING TOOL", _KT, "HANDLE BAR -J1D1", ["J1D1"], "Knurling", [], 4000),
    ("4H-KT-D3K", "KNURLING TOOL", _KT, "HANDLE BAR D3K/ U4D/D71/C350", ["D3K", "U4D", "D71", "C-350"], "Knurling", [], 5000),
    ("5H-KT-H100", "KNURLING TOOL", _KT, "HANDLE BAR - H-100", ["H-100"], "Knurling", [], 3000),
    ("6H-R-R50", "RADIUS ROLLER R-50", "Roller (Radius) (R)", _CNC, [], "Bending", ["BM01"], 80000),
    ("7H-R-R55", "RADIUS ROLLER R-55", "Roller (Radius) (R)", _CNC, [], "Bending", ["BM01"], 80000),
    ("8H-CD-CNC", "CLAMPING DIE", "Clamping Die (CD)", _CNC, [], "Bending", ["BM01"], 60000),
    ("9H-PD-CNC", "PR. DIE (SLEEVE)", "Pr. Die (Sleeve) (PD)", _CNC, [], "Bending", ["BM01"], 80000),
    ("10H-CC-CNC", "CNC COLLET", "CNC Collet (CC)", _CNC, [], "Bending", ["BM01"], 80000),
]


# ---------------------------------------------------------------------------
# Input shapes
# ---------------------------------------------------------------------------
class ToolIn(BaseModel):
    tool_code: str
    name: str                                   # M/C No. / Tool No. / Tool Coding column (e.g. KNURLING TOOL)
    tool_type: Optional[str] = None
    area: Optional[str] = None                  # Zone / Area / Location (e.g. HANDLE BAR)
    group_name: Optional[str] = None            # M/C NAME column (e.g. HANDLE BAR -J1A/ J1C1/ J1C5)
    parts: List[str] = []
    op_match: Optional[str] = None
    machines: List[str] = []
    life_limit: int = Field(gt=0)               # Till Today life (Nos.)
    warn_percent: int = Field(default=90, ge=50, le=99)
    used_before: int = Field(default=0, ge=0)
    remarks: Optional[str] = None


class ToolPatch(BaseModel):
    name: Optional[str] = None
    tool_type: Optional[str] = None
    area: Optional[str] = None
    group_name: Optional[str] = None
    parts: Optional[List[str]] = None
    op_match: Optional[str] = None
    machines: Optional[List[str]] = None
    life_limit: Optional[int] = Field(default=None, gt=0)
    warn_percent: Optional[int] = Field(default=None, ge=50, le=99)
    base_count: Optional[int] = Field(default=None, ge=0)
    remarks: Optional[str] = None


class MaintenanceIn(BaseModel):
    kind: Literal["Regrind", "Repair", "Replace", "Inspection", "Other"]
    done_on: Optional[date] = None
    notes: Optional[str] = None
    done_by: Optional[str] = None
    reset_counter: bool = True


class StatusIn(BaseModel):
    status: Literal["active", "in_maintenance", "retired"]


class MoveIn(BaseModel):
    machine_no: Optional[str] = None
    operator_name: Optional[str] = None
    note: Optional[str] = None


def _get_tool(db: Session, tool_id: int) -> dict:
    row = db.execute(text(_SELECT + " WHERE t.id = :id"), {"id": tool_id}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Tool not found")
    return _shape(row)


def _max_entry_id(db: Session) -> int:
    return int(db.execute(text("SELECT COALESCE(max(id), 0) FROM production_log_entries")).scalar() or 0)


def _insert_tool(db: Session, p: dict, who: str) -> int:
    return db.execute(text("""
        INSERT INTO tools (tool_code, name, tool_type, area, group_name, parts, op_match, machines, life_limit, warn_percent,
                           base_count, reset_entry_id, remarks, created_by)
        VALUES (:code, :name, :type, :area, :grp, :parts, :op, :machines, :life, :warn, :base, :reset, :remarks, :who)
        RETURNING id
    """), {"code": p["code"], "name": p["name"], "type": p.get("type"), "area": p.get("area"), "grp": p.get("group"),
           "parts": _join(p.get("parts")), "op": p.get("op"), "machines": _join(p.get("machines")), "life": p["life"],
           "warn": p.get("warn", 90), "base": p.get("base", 0), "reset": _max_entry_id(db), "remarks": p.get("remarks"),
           "who": who}).scalar()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.get("/types")
def tool_types(current_user=Depends(get_current_user)):
    """The legend of the sheet: tool type and its decided life."""
    return {"types": [{"code": c, "name": n, "life": l, "operation": o, "label": f"{n} ({c})"} for c, n, l, o in TYPES]}


@router.get("/sheet")
@_json_errors
def monthly_sheet(
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    area: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """One month of the sheet: a row per tool with the day-wise production quantity, the month total and the
    remaining life as the paper sheet works it out (decided life - the month's total)."""
    d1 = date(year, month, 1)
    d2 = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    days = calendar.monthrange(year, month)[1]

    tools = [_shape(r) for r in db.execute(text(_SELECT + " ORDER BY lower(coalesce(t.area, '')), t.id")).mappings().all()]
    daily: dict = {}
    for r in db.execute(text(f"""
        SELECT t.id AS tid, e.entry_date AS d, sum(e.produced_qty) AS q
        FROM tools t JOIN production_log_entries e ON {_MATCH}
        WHERE e.entry_date >= :d1 AND e.entry_date < :d2
        GROUP BY t.id, e.entry_date
    """), {"d1": d1, "d2": d2}):
        daily.setdefault(r.tid, {})[r.d.day] = float(r.q or 0)
    marks: dict = {}
    changes: dict = {}
    for r in db.execute(text("SELECT tool_id, done_on, kind, reset_counter FROM tool_maintenance WHERE done_on >= :d1 AND done_on < :d2 ORDER BY done_on, id"),
                        {"d1": d1, "d2": d2}):
        code = {"Replace": "TLC", "Regrind": "RG", "Repair": "RP", "Inspection": "IN"}.get(r.kind, "OT")
        marks.setdefault(r.tool_id, {}).setdefault(r.done_on.day, []).append(code)
        if r.reset_counter:
            changes[r.tool_id] = changes.get(r.tool_id, 0) + 1
    last = _last_use(db)

    areas = sorted({(t["area"] or "").strip() for t in tools if (t["area"] or "").strip()})
    want = (area or "").strip().lower()
    rows = []
    for t in tools:
        if want and (t["area"] or "").strip().lower() != want:
            continue
        qty = daily.get(t["id"], {})
        if t["state"] == "retired" and not qty:
            continue
        total = sum(qty.values())
        rows.append({
            "sr": len(rows) + 1, "id": t["id"], "tool_code": t["tool_code"], "area": t["area"], "group_name": t["group_name"],
            "name": t["name"], "tool_type": t["tool_type"], "life_limit": t["life_limit"],
            "days": {str(k): v for k, v in qty.items()}, "marks": {str(k): v for k, v in marks.get(t["id"], {}).items()},
            "total": total, "remaining_sheet": t["life_limit"] - total, "changes_in_month": changes.get(t["id"], 0),
            "used_total": t["used_total"], "percent": t["percent"], "state": t["state"],
            "where": _where_now(t, last.get(t["id"])), "parts_list": t["parts_list"], "op_match": t["op_match"],
        })
    alerts = [_alert_view(t) for t in tools if t["state"] in ("overdue", "due_soon")]
    alerts.sort(key=lambda a: (_ORDER[a["state"]], -a["percent"]))
    summary = {"total": len(tools), "ok": 0, "due_soon": 0, "overdue": 0, "in_maintenance": 0, "retired": 0}
    for t in tools:
        summary[t["state"]] += 1
    return {"form": FORM, "year": year, "month": month, "days": days, "area": area or "", "areas": areas,
            "rows": rows, "alerts": alerts, "summary": summary}


@router.get("")
@_json_errors
def list_tools(
    q: Optional[str] = None,
    state: Optional[str] = None,
    area: Optional[str] = None,
    active_only: bool = False,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    tools = [_shape(r) for r in db.execute(text(_SELECT + " ORDER BY t.tool_code")).mappings().all()]
    last = _last_use(db)
    summary = {"total": len(tools), "ok": 0, "due_soon": 0, "overdue": 0, "in_maintenance": 0, "retired": 0}
    for t in tools:
        summary[t["state"]] += 1
    needle = (q or "").strip().lower()
    out = []
    for t in tools:
        t["where"] = _where_now(t, last.get(t["id"]))
        if active_only and t["state"] == "retired":
            continue
        if state and t["state"] != state:
            continue
        if area and (t["area"] or "").lower() != area.lower():
            continue
        if needle and needle not in " ".join(str(t.get(k) or "") for k in ("tool_code", "name", "tool_type", "group_name", "parts", "area")).lower():
            continue
        out.append(t)
    out.sort(key=lambda t: (_ORDER[t["state"]], -t["percent"], t["tool_code"]))
    return {"tools": out, "summary": summary}


@router.post("", status_code=201)
@_json_errors
def create_tool(payload: ToolIn, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    _need(current_user, MANAGE_ROLES, "add tools")
    code = _clean(payload.tool_code, 50)
    name = _clean(payload.name, 150)
    if not code or not name:
        raise HTTPException(status_code=400, detail="Tool code and name are required")
    code = code.upper()
    if db.execute(text("SELECT 1 FROM tools WHERE upper(trim(tool_code)) = :c"), {"c": code}).first():
        raise HTTPException(status_code=409, detail=f"Tool code {code} already exists")
    new_id = _insert_tool(db, {
        "code": code, "name": name, "type": _clean(payload.tool_type, 50), "area": _clean(payload.area, 100),
        "group": _clean(payload.group_name, 200), "parts": payload.parts, "op": _clean(payload.op_match, 100),
        "machines": payload.machines, "life": payload.life_limit, "warn": payload.warn_percent,
        "base": payload.used_before, "remarks": _clean(payload.remarks),
    }, _who(current_user))
    db.commit()
    return {"id": new_id}


@router.post("/seed-from-sheet", status_code=201)
@_json_errors
def seed_from_sheet(db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """Adds the 10 tools of the current Excel sheet (5 knurling tools, 5 CNC bending tools). Existing codes are left alone."""
    _need(current_user, MANAGE_ROLES, "add tools")
    made = 0
    for code, name, ttype, group, parts, op, machines, life in SHEET_TOOLS:
        if db.execute(text("SELECT 1 FROM tools WHERE upper(trim(tool_code)) = :c"), {"c": code}).first():
            continue
        _insert_tool(db, {"code": code, "name": name, "type": ttype, "area": "HANDLE BAR", "group": group, "parts": parts,
                          "op": op, "machines": machines, "life": life}, _who(current_user))
        made += 1
    db.commit()
    return {"created": made, "already_there": len(SHEET_TOOLS) - made}


@router.get("/{tool_id}")
@_json_errors
def get_tool(tool_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    tool = _get_tool(db, tool_id)
    tool["where"] = _where_now(tool, _last_use(db).get(tool_id))
    maintenance = db.execute(text("""
        SELECT id, done_on, kind, notes, done_by, count_at_maintenance, reset_counter, created_by
        FROM tool_maintenance WHERE tool_id = :id ORDER BY done_on DESC, id DESC
    """), {"id": tool_id}).mappings().all()
    moves = db.execute(text("""
        SELECT id, machine_no, operator_name, note, auto, moved_by, moved_at
        FROM tool_moves WHERE tool_id = :id ORDER BY id DESC LIMIT 40
    """), {"id": tool_id}).mappings().all()
    entries = db.execute(text(f"""
        SELECT e.id, e.entry_date, e.line, e.part_number, e.operation_name, e.operator_name, e.machine_no,
               e.produced_qty, (e.id > t.reset_entry_id) AS counted
        FROM tools t JOIN production_log_entries e ON {_MATCH}
        WHERE t.id = :id
        ORDER BY e.entry_date DESC, e.id DESC LIMIT 20
    """), {"id": tool_id}).mappings().all()
    return {"tool": tool, "maintenance": [dict(m) for m in maintenance], "moves": [dict(m) for m in moves],
            "entries": [dict(e) for e in entries], "can_manage": _role(current_user) in MANAGE_ROLES,
            "can_record": _role(current_user) in FLOOR_ROLES, "is_admin": _role(current_user) == "admin"}


@router.patch("/{tool_id}")
@_json_errors
def edit_tool(tool_id: int, payload: ToolPatch, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    _need(current_user, MANAGE_ROLES, "edit tools")
    _get_tool(db, tool_id)
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and not _clean(data["name"], 150):
        raise HTTPException(status_code=400, detail="Name cannot be empty")
    sets, params = [], {"id": tool_id}
    for key, limit in (("name", 150), ("tool_type", 50), ("area", 100), ("group_name", 200), ("op_match", 100), ("remarks", 255)):
        if key in data:
            sets.append(f"{key} = :{key}")
            params[key] = _clean(data[key], limit)
    for key in ("parts", "machines"):
        if key in data and data[key] is not None:
            sets.append(f"{key} = :{key}")
            params[key] = _join(data[key])
    for key in ("life_limit", "warn_percent", "base_count"):
        if key in data and data[key] is not None:
            sets.append(f"{key} = :{key}")
            params[key] = data[key]
    if sets:
        db.execute(text(f"UPDATE tools SET {', '.join(sets)} WHERE id = :id"), params)
        db.commit()
    return {"id": tool_id}


@router.post("/{tool_id}/maintenance", status_code=201)
@_json_errors
def add_maintenance(tool_id: int, payload: MaintenanceIn, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    _need(current_user, FLOOR_ROLES, "record maintenance")
    tool = _get_tool(db, tool_id)
    if tool["status"] == "retired":
        raise HTTPException(status_code=400, detail="This tool is retired")
    db.execute(text("""
        INSERT INTO tool_maintenance (tool_id, done_on, kind, notes, done_by, count_at_maintenance, reset_counter, created_by)
        VALUES (:id, :d, :kind, :notes, :by, :count, :reset, :who)
    """), {"id": tool_id, "d": payload.done_on or date.today(), "kind": payload.kind, "notes": _clean(payload.notes, 500),
           "by": _clean(payload.done_by, 100), "count": tool["used_total"], "reset": payload.reset_counter, "who": _who(current_user)})
    if payload.reset_counter:
        db.execute(text("UPDATE tools SET base_count = 0, reset_entry_id = :r, status = 'active' WHERE id = :id"),
                   {"r": _max_entry_id(db), "id": tool_id})
    else:
        db.execute(text("UPDATE tools SET status = 'active' WHERE id = :id"), {"id": tool_id})
    db.commit()
    return {"id": tool_id}


@router.post("/{tool_id}/status")
@_json_errors
def set_status(tool_id: int, payload: StatusIn, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    _need(current_user, MANAGE_ROLES if payload.status == "retired" else FLOOR_ROLES, "change this status")
    _get_tool(db, tool_id)
    db.execute(text("UPDATE tools SET status = :s WHERE id = :id"), {"s": payload.status, "id": tool_id})
    db.commit()
    return {"id": tool_id, "status": payload.status}


@router.post("/{tool_id}/move", status_code=201)
@_json_errors
def move_tool(tool_id: int, payload: MoveIn, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    _need(current_user, FLOOR_ROLES, "move a tool")
    _get_tool(db, tool_id)
    machine, operator = _clean(payload.machine_no, 100), _clean(payload.operator_name, 100)
    if not machine and not operator:
        raise HTTPException(status_code=400, detail="Give a machine, an operator, or both")
    db.execute(text("UPDATE tools SET current_machine = :m, current_operator = :o, moved_at = now() WHERE id = :id"),
               {"m": machine, "o": operator, "id": tool_id})
    db.execute(text("""
        INSERT INTO tool_moves (tool_id, machine_no, operator_name, note, moved_by)
        VALUES (:id, :m, :o, :n, :who)
    """), {"id": tool_id, "m": machine, "o": operator, "n": _clean(payload.note), "who": _who(current_user)})
    db.commit()
    return {"id": tool_id}


@router.delete("/{tool_id}")
@_json_errors
def delete_tool(tool_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    _need(current_user, {"admin"}, "delete tools")
    tool = _get_tool(db, tool_id)
    used = db.execute(text("SELECT count(*) FROM production_log_entries WHERE upper(trim(tool_code)) = upper(trim(:c))"),
                      {"c": tool["tool_code"]}).scalar()
    maint = db.execute(text("SELECT count(*) FROM tool_maintenance WHERE tool_id = :id"), {"id": tool_id}).scalar()
    if used or maint or tool["used_since"] > 0:
        raise HTTPException(status_code=400, detail="This tool has history (production or maintenance). Retire it instead of deleting.")
    db.execute(text("DELETE FROM tools WHERE id = :id"), {"id": tool_id})
    db.commit()
    return {"deleted": tool_id}
