"""对读真源验收测试。

纯标准库 unittest，用独立临时 SQLite，不联网、不依赖 pytest。
覆盖题面：两听法对称、册面与实测打架、对拍先红、处决回执跟真源、候选可杀同侧、
半截半压锁、备节点不被带跑、齐册一致不打架、杀迹/组序/护名/RSS 不得冒充真源、
三帧不翻听、强写持久与清除、重启五格仍读。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

# 必须在 import app.* 之前把 DB 指到临时文件。
# 本机磁盘 fsync 极慢（建 15 表约 2s），验收库默认放内存盘 /dev/shm；
# 仍是每个用例独立的隔离文件，重启持久化用例在同一文件重开连接，照常有效。
_TMP_ROOT = os.environ.get("PRESSKILL_TEST_TMP") or (
    "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
)
_TMP = tempfile.mkdtemp(prefix="presskill_test_", dir=_TMP_ROOT)
os.environ["PRESSKILL_DB"] = str(Path(_TMP) / "case.db")

from app.db import db, init_schema  # noqa: E402
from app.services import oom as om  # noqa: E402


def fresh_db(path: str) -> None:
    """用全新文件重建 schema + 种子，保证每个用例独立。"""
    if os.path.exists(path):
        os.remove(path)
    for suffix in ("-wal", "-shm"):
        extra = path + suffix
        if os.path.exists(extra):
            os.remove(extra)
    os.environ["PRESSKILL_DB"] = path
    # config 在 import 时已固化路径，这里直接复用其模块变量做切换
    from app import config
    config.DB_PATH = Path(path)
    import app.db as dbmod
    dbmod.DB_PATH = Path(path)
    with db() as conn:
        init_schema(conn)


def seed_minimal(conn, node_id=1, used=7400, total=8192, trigger=85.0, procs=None):
    from app.services.common import now
    ts = now()
    conn.execute("INSERT OR IGNORE INTO nodes(id,name,active) VALUES (1,'主节点','是')")
    conn.execute("INSERT OR IGNORE INTO nodes(id,name,active) VALUES (2,'备节点','否')")
    conn.execute(
        "INSERT INTO pressure(node_id,used_mb,total_mb,score,at) VALUES (?,?,?,?,?)",
        (node_id, used, total, round(used / total * 100, 1), ts),
    )
    conn.execute(
        "INSERT INTO watermarks(node_id,low_pct,high_pct,crit_pct) VALUES (?,60,80,92)",
        (node_id,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO rules(id,trigger_score,sort_key,allow_kill,throttle_only,frozen) "
        "VALUES (1,?,'oom_score','是','否','否')",
        (trigger,),
    )
    conn.execute(
        "INSERT INTO throttle(node_id,mode,cap_mb,at) VALUES (?,?,?,?)",
        (node_id, "关闭", 0, ts),
    )
    if procs is None:
        procs = [(1, "编译器-甲", 1800, 850, "是", None, "否")]
    for pid, name, rss, score, alive, gid, prot in procs:
        conn.execute(
            "INSERT INTO procs(id,node_id,name,rss_mb,oom_score,alive,group_id,protected,started_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (pid, node_id, name, rss, score, alive, gid, prot, ts),
        )


def switch_node(conn, node_id: int) -> None:
    conn.execute("UPDATE nodes SET active='否'")
    conn.execute("UPDATE nodes SET active='是' WHERE id=?", (node_id,))


def set_used(conn, node_id: int, used: int) -> None:
    total = conn.execute(
        "SELECT total_mb FROM pressure WHERE node_id=?", (node_id,)
    ).fetchone()["total_mb"]
    om.bump_pressure(conn, node_id, used - conn.execute(
        "SELECT used_mb FROM pressure WHERE node_id=?", (node_id,)
    ).fetchone()["used_mb"])
    assert conn.execute(
        "SELECT used_mb FROM pressure WHERE node_id=?", (node_id,)
    ).fetchone()["used_mb"] == used
    om.refresh_verify(conn, node_id)


class VerifyTestBase(unittest.TestCase):
    def setUp(self):
        self.dbpath = os.path.join(_TMP, f"{self._testMethodName}.db")
        fresh_db(self.dbpath)
        with db() as conn:
            seed_minimal(conn)
            om.refresh_verify(conn, 1)

    def verdict(self, conn=None):
        if conn is None:
            with db() as c:
                return om.evaluate_verify(c, 1)
        return om.evaluate_verify(conn, 1)


class TestBaseline(VerifyTestBase):
    def test_seed_high_pressure_consistent_is_green_and_killable(self):
        # 种子占用 7400/8192 ≈ 90.3%，触发分 85，投影与实测都判高压 → 绿、可杀
        with db() as conn:
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.GREEN)
            self.assertEqual(v["投影判定"], om.HIGH)
            self.assertEqual(v["实测判定"], om.HIGH)
            self.assertEqual(v["采信判定"], om.HIGH)
            self.assertEqual(v["对读可杀"], "是")
            self.assertEqual(v["触发分"], 85.0)

    def test_low_pressure_consistent_is_green_but_not_killable(self):
        with db() as conn:
            set_used(conn, 1, 2000)  # 24.4% < 85
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.GREEN)
            self.assertEqual(v["实测判定"], om.CLEAR)
            self.assertEqual(v["投影判定"], om.CLEAR)
            self.assertEqual(v["对读可杀"], "否")


class TestTwoSourcesSymmetric(VerifyTestBase):
    def _force(self, conn, text):
        om.set_override(conn, 1, text)
        om.refresh_verify(conn, 1)

    def test_book_source_low_usage_but_book_says_high_still_killable(self):
        # 占用已低，但压力册强写仍报高压可杀；听压力册 → 采信高压，不得改口解除
        with db() as conn:
            set_used(conn, 1, 2000)
            self._force(conn, "占用低 仍 高压可杀（强写）")
            om.set_setting(conn, om.SOURCE_BOOK)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.RED)  # 投影与实测相反 → 对拍红
            self.assertEqual(v["采信判定"], om.HIGH)
            # 红态下对读可杀必须为否（对拍先红，再谈处决）
            self.assertEqual(v["对读可杀"], "否")

    def test_measured_source_low_usage_book_says_high_rejects_kill(self):
        # 同一场景，听实测 → 采信已解除，即使册面写高压也不得杀选成功
        with db() as conn:
            set_used(conn, 1, 2000)
            self._force(conn, "占用低 仍 高压可杀（强写）")
            om.set_setting(conn, om.SOURCE_MEASURED)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.RED)
            self.assertEqual(v["采信判定"], om.CLEAR)
            self.assertEqual(v["对读可杀"], "否")
            # 对拍先红：闸门在红态下先报对拍红，无论听法都不放行处决
            self.assertEqual(om.kill_gate(conn, 1), "失败:对读对拍红")
            # 但采信侧必须是实测的已解除（不是册面的高压），证明没有翻听
            self.assertEqual(v["采信判定"], om.CLEAR)

    def test_measured_source_high_usage_book_says_cleared_rejects_book(self):
        # 反向：占用仍高，册面却写已解除；听实测 → 仍采信高压
        with db() as conn:
            set_used(conn, 1, 7800)  # 95.2% 高压
            self._force(conn, "占用高 但 已解除（强写）")
            om.set_setting(conn, om.SOURCE_MEASURED)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.RED)
            self.assertEqual(v["实测判定"], om.HIGH)
            self.assertEqual(v["采信判定"], om.HIGH)

    def test_book_source_high_usage_book_says_cleared_follows_book(self):
        # 同场景听压力册 → 采信册面的已解除，占用再高也不得当高压杀
        with db() as conn:
            set_used(conn, 1, 7800)
            self._force(conn, "占用高 但 已解除（强写）")
            om.set_setting(conn, om.SOURCE_BOOK)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.RED)
            self.assertEqual(v["采信判定"], om.CLEAR)
            # 红态闸门先报对拍红；采信侧跟随册面为已解除，占用再高也不当高压杀
            self.assertEqual(om.kill_gate(conn, 1), "失败:对读对拍红")
            self.assertEqual(v["采信判定"], om.CLEAR)

    def test_source_is_exclusive_and_persists_across_three_frames(self):
        with db() as conn:
            om.set_setting(conn, om.SOURCE_MEASURED)
        for _ in range(3):
            with db() as conn:
                om.refresh_verify(conn, 1)
                self.assertEqual(om.get_setting(conn)["source"], om.SOURCE_MEASURED)
                self.assertEqual(om.evaluate_verify(conn, 1)["听法"], om.SOURCE_MEASURED)

    def test_illegal_source_rejected(self):
        with db() as conn:
            with self.assertRaises(ValueError):
                om.set_setting(conn, "第三种听法")


class TestCrossRedFirst(VerifyTestBase):
    def test_missing_book_projection_is_red(self):
        with db() as conn:
            conn.execute("DELETE FROM verify_proj WHERE node_id=1 AND kind='压力册'")
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.RED)
            self.assertIn("缺对读投影区或无判词", v["红因"])

    def test_projection_without_verdict_token_is_red(self):
        with db() as conn:
            om.set_override(conn, 1, "占用7400/8192 分90.3")  # 无判词
            om.refresh_verify(conn, 1)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["投影判定"], None)
            self.assertEqual(v["对拍"], om.RED)

    def test_missing_trigger_score_is_red(self):
        with db() as conn:
            conn.execute("DELETE FROM rules WHERE id=1")  # 整行缺失即缺触发分
            om.refresh_verify(conn, 1)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.RED)
            self.assertIn("缺触发分", v["红因"])

    def test_override_text_must_not_equal_usage_string(self):
        # 投影原文禁止与占用抄成同一句充数：纯占用句无判词 → 红
        with db() as conn:
            set_used(conn, 1, 2000)
            om.set_override(conn, 1, "占用2000/8192")
            om.refresh_verify(conn, 1)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对拍"], om.RED)


class TestKillReceiptFollowsSource(VerifyTestBase):
    def test_kill_blocked_when_gate_red_and_receipt_recorded(self):
        with db() as conn:
            set_used(conn, 1, 2000)
            om.set_override(conn, 1, "占用低 仍 高压可杀（强写）")
            om.refresh_verify(conn, 1)
            om.set_setting(conn, om.SOURCE_MEASURED)  # 实测解除、册面高压 → 红
        # 走服务层处决主逻辑
        with db() as conn:
            r = om.execute_kill(conn, 1, 1)
            self.assertTrue(r["结果"].startswith("失败"))
            # 进程仍活
            self.assertEqual(conn.execute(
                "SELECT alive FROM procs WHERE id=1").fetchone()["alive"], "是")
            receipt = om.latest_kill_receipt(conn, 1)
            self.assertTrue(receipt["result"].startswith("失败"))
            self.assertGreater(receipt["字数"], 0)

    def test_kill_succeeds_when_green_high_book_source(self):
        with db() as conn:
            om.set_setting(conn, om.SOURCE_BOOK)  # 种子即一致高压、绿
            r = om.execute_kill(conn, 1, 1)
            self.assertEqual(r["结果"], "成功")
            receipt = om.latest_kill_receipt(conn, 1)
            self.assertEqual(receipt["result"], "成功")
            self.assertEqual(receipt["proc_name"], "编译器-甲")

    def test_three_evidence_same_side(self):
        # 投影原文、占用数字、壬字数三件须同时支一侧：处决前快照绿态高压，处决后看成功回执
        with db() as conn:
            om.set_setting(conn, om.SOURCE_BOOK)
            before = om.evaluate_verify(conn, 1)
            self.assertEqual(before["对拍"], om.GREEN)
            self.assertEqual(before["采信判定"], om.HIGH)
            self.assertIsNotNone(before["投影原文"])
            self.assertIsNotNone(before["占用"]["used_mb"])
            r = om.execute_kill(conn, 1, 1)
            self.assertTrue(r["结果"].startswith("成功"))
            receipt = om.latest_kill_receipt(conn, 1)
            # 三件同侧：投影/占用都支高压（before），回执为成功（壬字数>0 且非失败）
            self.assertEqual(receipt["字数"], len("成功"))
            self.assertFalse(receipt["result"].startswith("失败"))


class TestCandidateKillableSameSide(VerifyTestBase):
    def test_candidate_kill_flag_matches_verify_side(self):
        with db() as conn:
            # 绿态高压 → 对读可杀是，候选可杀也是（非受护）
            om.set_setting(conn, om.SOURCE_BOOK)
            v = om.evaluate_verify(conn, 1)
            self.assertEqual(v["对读可杀"], "是")
            cands = om.list_candidates(conn, 1)
            self.assertEqual(cands[0]["可杀"], "是")

            # 制造红态：候选可杀仍按受护计算，但对读闸门必须先红，禁止冒充真源放行
            set_used(conn, 1, 2000)
            om.set_override(conn, 1, "占用低 仍 高压可杀（强写）")
            om.refresh_verify(conn, 1)
            self.assertEqual(om.evaluate_verify(conn, 1)["对拍"], om.RED)
            self.assertIsNotNone(om.kill_gate(conn, 1))


class TestHalfPressure(VerifyTestBase):
    def test_bump_blocked_while_inflight_open(self):
        with db() as conn:
            om.open_inflight(conn, 1, "升压", "手动半压")
        with db() as conn:
            with self.assertRaises(om.InflightOpenError):
                om.bump_down(conn, 1, 200)
            # 压感未变
            used = conn.execute("SELECT used_mb FROM pressure WHERE node_id=1").fetchone()["used_mb"]
            self.assertEqual(used, 7400)

    def test_kill_blocked_while_inflight(self):
        with db() as conn:
            om.open_inflight(conn, 1, "升压", "手动半压")
            gate = om.kill_gate(conn, 1)
            self.assertEqual(gate, "失败:半压在途未收口")

    def test_inflight_finish_failed_then_bump_allowed(self):
        with db() as conn:
            om.open_inflight(conn, 1, "升压", "手动半压")
            inflight_id = conn.execute(
                "SELECT id FROM inflight WHERE state='进行中'").fetchone()["id"]
            state = om.finish_inflight(conn, 1, inflight_id, False)
            self.assertEqual(state, "失败")
            # 收口后降压放行
            p = om.bump_down(conn, 1, 200)
            self.assertEqual(p["used_mb"], 7200)


class TestBackupNodeIsolation(VerifyTestBase):
    def test_backup_verify_not_driven_by_primary_override(self):
        with db() as conn:
            # 备节点低压数据
            seed_minimal(conn, node_id=2, used=2100, procs=[
                (2, "旁路缓存", 800, 400, "是", None, "否")])
            om.refresh_verify(conn, 2)
            # 主节点强写高压
            om.set_override(conn, 1, "占用低 仍 高压可杀（主强写）")
            om.refresh_verify(conn, 1)
            switch_node(conn, 2)
            v2 = om.evaluate_verify(conn, 2)
            # 备节点投影不含主节点强写文案，实测低压 → 解除、绿
            self.assertNotIn("主强写", v2["投影原文"] or "")
            self.assertEqual(v2["实测判定"], om.CLEAR)
            self.assertEqual(v2["对拍"], om.GREEN)
            self.assertEqual(v2["对读可杀"], "否")


class TestConsistentBookNotFighting(VerifyTestBase):
    def test_consistent_book_and_measured_no_red(self):
        # 齐册壬甲一致袋：无强写、投影随实测生成，高低两侧都不得无故打架
        for used, expect in ((7400, om.HIGH), (2000, om.CLEAR)):
            with db() as conn:
                set_used(conn, 1, used)
                v = om.evaluate_verify(conn, 1)
                self.assertEqual(v["投影判定"], v["实测判定"])
                self.assertEqual(v["对拍"], om.GREEN)
                self.assertEqual(v["采信判定"], expect)

    def test_override_clear_restores_consistency(self):
        with db() as conn:
            set_used(conn, 1, 2000)
            om.set_override(conn, 1, "占用低 仍 高压可杀（强写）")
            om.refresh_verify(conn, 1)
            self.assertEqual(om.evaluate_verify(conn, 1)["对拍"], om.RED)
            om.clear_override(conn, 1)
            om.refresh_verify(conn, 1)
            self.assertEqual(om.evaluate_verify(conn, 1)["对拍"], om.GREEN)


class TestImpostorEvidenceCannotBeSource(VerifyTestBase):
    def test_trail_group_protect_rss_do_not_change_verdict(self):
        with db() as conn:
            om.set_override(conn, 1, "占用低 仍 高压可杀（强写）")
            om.refresh_verify(conn, 1)
            om.set_setting(conn, om.SOURCE_MEASURED)
            set_used(conn, 1, 2000)
            before = om.evaluate_verify(conn, 1)
            # 加杀迹事件、迁群、加护名 —— 都不得改变对读采信判定
            om.add_event(conn, 1, "处决", "旁证事件")
            conn.execute("UPDATE procs SET group_id=2 WHERE id=1")
            conn.execute("INSERT INTO protect(node_id,proc_id,reason,expires_at,active) "
                         "VALUES (1,1,'临时护名',NULL,'是')")
            conn.execute("UPDATE procs SET protected='是' WHERE id=1")
            after = om.evaluate_verify(conn, 1)
            self.assertEqual(after["采信判定"], before["采信判定"])
            self.assertEqual(after["对拍"], om.RED)
            # 护名挡杀走的是受护分支，不得被当成对读真源放行
            self.assertIsNotNone(om.kill_gate(conn, 1))


class TestRestartPersistence(VerifyTestBase):
    def test_five_fields_survive_reopen(self):
        with db() as conn:
            set_used(conn, 1, 2000)
            om.set_setting(conn, om.SOURCE_MEASURED)
            om.set_override(conn, 1, "占用低 仍 高压可杀（强写）")
            om.refresh_verify(conn, 1)
        # 处决产生一条壬回执
        with db() as conn:
            om.execute_kill(conn, 1, 1)
        # 用一条全新的 sqlite 连接重开同一文件，模拟进程重开
        new = sqlite3.connect(self.dbpath)
        new.row_factory = sqlite3.Row
        try:
            nid = om.active_node_id(new)
            v = om.evaluate_verify(new, nid)
            receipt = om.latest_kill_receipt(new, nid)
            self.assertIsNotNone(v["投影原文"])
            self.assertIsNotNone(v["占用"]["used_mb"])
            self.assertIsNotNone(v["压力分"])
            self.assertIsNotNone(v["触发分"])
            self.assertTrue(receipt.get("id") is not None)
            self.assertEqual(om.get_setting(new)["source"], om.SOURCE_MEASURED)
            self.assertTrue(om.get_override(new, nid).get("projection", "").endswith("（强写）"))
        finally:
            new.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
