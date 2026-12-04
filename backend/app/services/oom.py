from __future__ import annotations
import sqlite3
from app.services.common import now, row_dict

# 对读真源的两种听法，一次只允许听一种
SOURCE_BOOK = "压力册"
SOURCE_MEASURED = "实测"
SOURCES = (SOURCE_BOOK, SOURCE_MEASURED)

# 对拍结论
RED = "红"
GREEN = "绿"

# 压力册投影里的判词记号（强写文案也必须含这些词才能被读出判定）
TOKEN_HIGH = "高压可杀"
TOKEN_CLEAR = "已解除"

# 判定结论
HIGH = "高压可杀"
CLEAR = "已解除"
UNKNOWN = None


def get_setting(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM verify_setting WHERE id=1").fetchone()
    if not row:
        conn.execute("INSERT INTO verify_setting(id, source) VALUES (1, ?)", (SOURCE_BOOK,))
        row = conn.execute("SELECT * FROM verify_setting WHERE id=1").fetchone()
    return row_dict(row)


def set_setting(conn: sqlite3.Connection, source: str) -> dict:
    if source not in SOURCES:
        raise ValueError(f"非法听法: {source}")
    get_setting(conn)
    conn.execute("UPDATE verify_setting SET source=? WHERE id=1", (source,))
    return get_setting(conn)


def get_override(conn: sqlite3.Connection, node_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM projection_override WHERE node_id=?", (node_id,)
    ).fetchone()
    return row_dict(row) if row else {}


def set_override(conn: sqlite3.Connection, node_id: int, projection: str) -> dict:
    if not projection or not projection.strip():
        raise ValueError("强写投影不能为空")
    conn.execute(
        "INSERT INTO projection_override(node_id, projection, at) VALUES (?,?,?) "
        "ON CONFLICT(node_id) DO UPDATE SET projection=excluded.projection, at=excluded.at",
        (node_id, projection, now()),
    )
    return get_override(conn, node_id)


def clear_override(conn: sqlite3.Connection, node_id: int) -> None:
    conn.execute("DELETE FROM projection_override WHERE node_id=?", (node_id,))


def parse_book_verdict(projection: str | None) -> str | None:
    """只读投影原文里的判词记号，不重算公式。无判词或缺区即为读不出（None→对拍红）。"""
    if not projection:
        return UNKNOWN
    if TOKEN_HIGH in projection:
        return HIGH
    if TOKEN_CLEAR in projection:
        return CLEAR
    return UNKNOWN


def measured_verdict(conn: sqlite3.Connection, node_id: int) -> tuple[str | None, float | None]:
    """实测判定：占用相对总内存与触发分的可核关系。score >= trigger_score 即高压。"""
    p = get_pressure(conn, node_id)
    rules = get_rules(conn)
    trigger = rules.get("trigger_score")
    if trigger is None or not p:
        return UNKNOWN, trigger
    score = float(p.get("score") or 0)
    return (HIGH if score >= float(trigger) else CLEAR), float(trigger)


def has_inflight(conn: sqlite3.Connection, node_id: int) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM inflight WHERE node_id=? AND state='进行中'", (node_id,)
    ).fetchone()
    return int(row["c"]) > 0


def _book_projection(p: dict, trigger) -> str:
    used = p.get("used_mb", 0)
    total = p.get("total_mb", 0)
    score = p.get("score", 0)
    verdict = HIGH if (trigger is not None and float(score or 0) >= float(trigger)) else CLEAR
    return f"占用{used}/{total} 分{score} {verdict}"


def refresh_verify(conn: sqlite3.Connection, node_id: int) -> None:
    p = get_pressure(conn, node_id)
    alive = conn.execute(
        "SELECT COUNT(*) AS c, COALESCE(SUM(rss_mb),0) AS s FROM procs WHERE node_id=? AND alive='是'",
        (node_id,),
    ).fetchone()
    dead = conn.execute(
        "SELECT COUNT(*) AS c FROM procs WHERE node_id=? AND alive='否'",
        (node_id,),
    ).fetchone()
    th = get_throttle(conn, node_id)
    rules = get_rules(conn)
    override = get_override(conn, node_id)
    book_proj = override.get("projection") if override else None
    if not book_proj:
        book_proj = _book_projection(p, rules.get("trigger_score"))
    projections = [
        ("压力册", book_proj),
        ("进程台账", f"存活{alive['c']} RSS合计{alive['s']} 已死{dead['c']}"),
        ("限流态", f"{th.get('mode','无')}|帽{th.get('cap_mb',0)}"),
    ]
    conn.execute("DELETE FROM verify_proj WHERE node_id=?", (node_id,))
    ts = now()
    for kind, proj in projections:
        conn.execute(
            "INSERT INTO verify_proj(node_id, kind, projection, at) VALUES (?,?,?,?)",
            (node_id, kind, proj, ts),
        )


def _book_row(conn: sqlite3.Connection, node_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM verify_proj WHERE node_id=? AND kind='压力册' ORDER BY id DESC LIMIT 1",
        (node_id,),
    ).fetchone()
    return row_dict(row) if row else {}


def latest_kill_receipt(conn: sqlite3.Connection, node_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM kill_log WHERE node_id=? ORDER BY id DESC LIMIT 1", (node_id,)
    ).fetchone()
    out = row_dict(row) if row else {}
    if out:
        out["字数"] = len(str(out.get("result", "")))
    return out


def evaluate_verify(conn: sqlite3.Connection, node_id: int) -> dict:
    """对拍引擎：投影判定 vs 实测判定，按当前唯一听法给出采信侧、红绿、对读可杀。"""
    setting = get_setting(conn)
    source = setting["source"]
    p = get_pressure(conn, node_id)
    book_row = _book_row(conn, node_id)
    book_text = book_row.get("projection")
    book_verdict = parse_book_verdict(book_text)
    m_verdict, trigger = measured_verdict(conn, node_id)

    reasons = []
    if trigger is None:
        reasons.append("缺触发分")
    if book_verdict is UNKNOWN:
        reasons.append("缺对读投影区或无判词")

    # 两侧都读得出才谈得上一致/打架；任一侧读不出直接红
    conflict = (
        book_verdict is not UNKNOWN
        and m_verdict is not UNKNOWN
        and book_verdict != m_verdict
    )
    if conflict:
        reasons.append(f"投影判{book_verdict}与实测判{m_verdict}相反")

    if source == SOURCE_BOOK:
        accepted = book_verdict
    else:
        accepted = m_verdict

    if reasons:
        cross = RED
    else:
        cross = GREEN

    return {
        "听法": source,
        "投影原文": book_text,
        "占用": {"used_mb": p.get("used_mb"), "total_mb": p.get("total_mb"), "score": p.get("score")},
        "压力分": p.get("score"),
        "触发分": trigger,
        "投影判定": book_verdict,
        "实测判定": m_verdict,
        "采信判定": accepted,
        "对拍": cross,
        "对读可杀": "是" if (cross == GREEN and accepted == HIGH) else "否",
        "红因": reasons,
        "投影at": book_row.get("at"),
    }


def kill_gate(conn: sqlite3.Connection, node_id: int) -> str | None:
    """处决前对读闸门。返回 None 放行，否则返回失败回执文案（仍写 kill_log）。"""
    if has_inflight(conn, node_id):
        return "失败:半压在途未收口"
    verdict = evaluate_verify(conn, node_id)
    if verdict["对拍"] == RED:
        return "失败:对读对拍红"
    if verdict["采信判定"] != HIGH:
        return f"失败:真源{verdict['听法']}判{verdict['采信判定']}不得处决"
    return None


class VerifyError(Exception):
    """对读领域错误基类，路由层据此映射 HTTP 状态。"""


class NotFoundError(VerifyError):
    pass


class InflightOpenError(VerifyError):
    pass


def bump_up(conn: sqlite3.Connection, node_id: int, delta_mb: int) -> dict:
    if has_inflight(conn, node_id):
        raise InflightOpenError("半压在途未收口，改压感已拒")
    p = bump_pressure(conn, node_id, abs(int(delta_mb)))
    add_event(conn, node_id, "加压", f"+{delta_mb}")
    rules = get_rules(conn)
    if float(p.get("score") or 0) >= float(rules.get("trigger_score", 85)):
        conn.execute(
            "INSERT INTO inflight(node_id, kind, target, state, score_at_start, at) VALUES (?,?,?,?,?,?)",
            (node_id, "升压", "自动", "进行中", p.get("score", 0), now()),
        )
    refresh_verify(conn, node_id)
    return p


def bump_down(conn: sqlite3.Connection, node_id: int, delta_mb: int) -> dict:
    if has_inflight(conn, node_id):
        raise InflightOpenError("半压在途未收口，改压感已拒")
    p = bump_pressure(conn, node_id, -abs(int(delta_mb)))
    add_event(conn, node_id, "降压", f"-{delta_mb}")
    refresh_verify(conn, node_id)
    return p


def open_inflight(conn: sqlite3.Connection, node_id: int, kind: str, target: str) -> None:
    p = get_pressure(conn, node_id)
    conn.execute(
        "INSERT INTO inflight(node_id, kind, target, state, score_at_start, at) VALUES (?,?,?,?,?,?)",
        (node_id, kind, target, "进行中", float(p.get("score") or 0), now()),
    )
    add_event(conn, node_id, "半压开", target)


def finish_inflight(conn: sqlite3.Connection, node_id: int, inflight_id: int, success: bool) -> str:
    row = conn.execute(
        "SELECT * FROM inflight WHERE id=? AND node_id=?", (inflight_id, node_id)
    ).fetchone()
    if not row:
        raise NotFoundError("半压行不存在")
    state = "完成" if success else "失败"
    conn.execute("UPDATE inflight SET state=? WHERE id=?", (state, inflight_id))
    add_event(conn, node_id, "半压收", f"{inflight_id}|{state}")
    return state


def execute_kill(conn: sqlite3.Connection, node_id: int, proc_id: int) -> dict:
    """处决业务主逻辑（不含 HTTP）。对读闸门最先，任何失败都写 kill_log。"""
    rules = get_rules(conn)
    th = get_throttle(conn, node_id)
    p = get_pressure(conn, node_id)
    score = float(p.get("score") or 0)
    proc = conn.execute(
        "SELECT * FROM procs WHERE id=? AND node_id=?", (proc_id, node_id)
    ).fetchone()
    if not proc:
        raise NotFoundError("进程不存在")
    name = proc["name"]
    result = "成功"
    gate = kill_gate(conn, node_id)
    if gate:
        result = gate
    elif rules.get("frozen") == "是":
        result = "失败:压规已冻结"
    elif rules.get("allow_kill") != "是" or rules.get("throttle_only") == "是":
        result = "失败:仅限流禁处决"
    elif th.get("mode") == "开启" and rules.get("throttle_only") == "是":
        result = "失败:限流档禁处决"
    elif proc["alive"] != "是":
        result = "失败:已死"
    elif int(proc["id"]) in protected_ids(conn, node_id):
        result = "失败:受护"
    else:
        conn.execute("UPDATE procs SET alive='否' WHERE id=?", (proc_id,))
        bump_pressure(conn, node_id, -int(proc["rss_mb"]))
        score = float(get_pressure(conn, node_id).get("score") or 0)
    conn.execute(
        "INSERT INTO kill_log(node_id, proc_id, proc_name, result, score_seen, at) VALUES (?,?,?,?,?,?)",
        (node_id, proc_id, name, result, score, now()),
    )
    add_event(conn, node_id, "处决", f"{result}|{name}")
    refresh_verify(conn, node_id)
    return {"结果": result, "进程": name, "压感分": score}


def active_node_id(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT id FROM nodes WHERE active='是' ORDER BY id LIMIT 1").fetchone()
    if not row:
        raise RuntimeError("无活动节点")
    return int(row["id"])


def get_pressure(conn: sqlite3.Connection, node_id: int) -> dict:
    row = conn.execute("SELECT * FROM pressure WHERE node_id=?", (node_id,)).fetchone()
    return row_dict(row)


def get_rules(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM rules WHERE id=1").fetchone()
    return row_dict(row)


def get_watermarks(conn: sqlite3.Connection, node_id: int) -> dict:
    row = conn.execute("SELECT * FROM watermarks WHERE node_id=?", (node_id,)).fetchone()
    return row_dict(row)


def get_throttle(conn: sqlite3.Connection, node_id: int) -> dict:
    row = conn.execute("SELECT * FROM throttle WHERE node_id=?", (node_id,)).fetchone()
    return row_dict(row)


def add_event(conn: sqlite3.Connection, node_id: int, kind: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO events(node_id, kind, detail, at) VALUES (?,?,?,?)",
        (node_id, kind, detail, now()),
    )


def protected_ids(conn: sqlite3.Connection, node_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT proc_id FROM protect WHERE node_id=? AND active='是'",
        (node_id,),
    ).fetchall()
    ids = {int(r["proc_id"]) for r in rows}
    for r in conn.execute(
        "SELECT id FROM procs WHERE node_id=? AND protected='是' AND alive='是'",
        (node_id,),
    ):
        ids.add(int(r["id"]))
    return ids


def list_candidates(conn: sqlite3.Connection, node_id: int) -> list[dict]:
    rules = get_rules(conn)
    sort_key = (rules or {}).get("sort_key") or "oom_score"
    rows = conn.execute(
        "SELECT * FROM procs WHERE node_id=? AND alive='是' ORDER BY id",
        (node_id,),
    ).fetchall()
    prot = protected_ids(conn, node_id)
    items = []
    for r in rows:
        d = row_dict(r)
        d["受护"] = "是" if int(d["id"]) in prot else "否"
        d["可杀"] = "否" if d["受护"] == "是" else "是"
        items.append(d)
    if sort_key == "rss_mb":
        items.sort(key=lambda x: (-int(x["rss_mb"]), int(x["id"])))
    elif sort_key == "started_at":
        items.sort(key=lambda x: (x["started_at"], -int(x["oom_score"])))
    else:
        items.sort(key=lambda x: (-int(x["oom_score"]), -int(x["rss_mb"]), int(x["id"])))
    items.sort(key=lambda x: (0 if x["可杀"] == "是" else 1,))
    return items


def recompute_score(conn: sqlite3.Connection, node_id: int) -> float:
    p = get_pressure(conn, node_id)
    if not p or not p.get("total_mb"):
        return 0.0
    used = int(p["used_mb"])
    total = int(p["total_mb"])
    score = round(used / total * 100.0, 1)
    conn.execute(
        "UPDATE pressure SET score=?, at=? WHERE node_id=?",
        (score, now(), node_id),
    )
    return score


def bump_pressure(conn: sqlite3.Connection, node_id: int, delta_mb: int) -> dict:
    p = get_pressure(conn, node_id)
    used = max(0, min(int(p["total_mb"]), int(p["used_mb"]) + delta_mb))
    conn.execute(
        "UPDATE pressure SET used_mb=?, at=? WHERE node_id=?",
        (used, now(), node_id),
    )
    score = recompute_score(conn, node_id)
    out = get_pressure(conn, node_id)
    out["score"] = score
    return out
