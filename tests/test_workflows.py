from __future__ import annotations

import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

TEST_DIR = tempfile.TemporaryDirectory()
os.environ["RQ_DATA_DIR"] = TEST_DIR.name

from app import db, exporter, importer, repository  # noqa: E402
from app import main as app_main  # noqa: E402
from app import version as app_info  # noqa: E402


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def setUp(self):
        db.init_db()
        db.clear_all_data()

    def test_export_restore_preserves_own_event_metadata_and_title(self):
        hid = repository.ensure_household("张三")
        own_eid = repository.create_own_event("父亲七十大寿", "寿宴", "2024-05-01", "本家备注", None)
        repository.add_gift(hid, "in", 500, 100, "2024-05-01", own_eid, "寿宴礼金", None)
        repository.add_gift(hid, "out", 300, 0, "2024-06-01", None, "结婚", None, reason="结婚")

        workbook, _ = exporter.build_workbook({})
        path = Path(TEST_DIR.name) / "restore.xlsx"
        path.write_bytes(workbook.getvalue())
        preview = importer.parse_file(path)
        self.assertEqual(preview.total_gifts, 2)
        own_rows = [g for g in preview.gifts if g.direction == "in"]
        self.assertTrue(own_rows[0].event_is_own)
        self.assertEqual(own_rows[0].event_note, "本家备注")

        db.clear_all_data()
        result = repository.commit_import(
            preview.gifts, None, None, do_backup=False, skip_duplicates=False
        )
        self.assertEqual(result["gifts"], 2)
        events = repository.event_list()
        own = next(e for e in events if e["title"] == "父亲七十大寿")
        outgoing = next(e for e in events if e["title"] == "赴张三家·结婚")
        self.assertEqual(own["is_own"], 1)
        self.assertEqual(outgoing["is_own"], 0)
        self.assertNotIn("赴张三家·赴", outgoing["title"])

    def test_duplicate_import_is_detected_and_skipped_by_default(self):
        gifts = [
            importer.ParsedGift("out", "李四", 500, 0, "2025-01-02", "结婚", "婚嫁", "", "吃酒", 2),
            importer.ParsedGift("in", "王五", 800, 100, "2025-02-03", "我家办事", "婚嫁", "", "礼金明细", 3,
                                event_is_own=True),
        ]
        first = repository.commit_import(gifts, None, None, do_backup=False, skip_duplicates=False)
        self.assertEqual(first["gifts"], 2)
        self.assertEqual(repository.analyze_import_duplicates(gifts)["matching_rows"], 2)

        second = repository.commit_import(gifts, None, None, do_backup=False, skip_duplicates=True)
        self.assertEqual(second["gifts"], 0)
        self.assertEqual(second["skipped_duplicates"], 2)
        self.assertEqual(repository.existing_gift_count(), 2)
        self.assertEqual(importer.import_content_hash(gifts), importer.import_content_hash(list(gifts)))

    def test_manual_outgoing_gift_creates_and_reuses_event(self):
        hid = repository.ensure_household("赵六")
        first_gid = repository.add_gift(
            hid, "out", 500, 0, "2025-03-01", None, "结婚", None, reason="结婚"
        )
        repository.add_gift(
            hid, "out", 200, 0, "2025-03-01", None, "结婚·补记", None, reason="结婚"
        )
        with db.get_conn() as conn:
            gift = conn.execute("SELECT event_id FROM gifts WHERE id=?", (first_gid,)).fetchone()
            events = conn.execute("SELECT title,event_type,is_own FROM events").fetchall()
        self.assertIsNotNone(gift["event_id"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["title"], "赴赵六家·结婚")
        self.assertEqual(events[0]["event_type"], "婚嫁")
        self.assertEqual(events[0]["is_own"], 0)

    def test_delete_event_backs_up_and_backup_names_do_not_collide(self):
        hid = repository.ensure_household("孙七")
        eid = repository.create_own_event("乔迁", "乔迁", "2025-04-01", None, None)
        repository.add_gift(hid, "in", 600, 0, "2025-04-01", eid, None, None)

        first = db.backup_db()
        second = db.backup_db()
        self.assertNotEqual(first, second)
        self.assertTrue(Path(first).exists())
        self.assertTrue(Path(second).exists())

        before = len(list(db.BACKUP_DIR.glob("ledger_*.db")))
        self.assertTrue(repository.delete_event(eid))
        after = len(list(db.BACKUP_DIR.glob("ledger_*.db")))
        self.assertEqual(after, before + 1)
        self.assertIsNone(repository.event_detail(eid))
        self.assertEqual(repository.existing_gift_count(), 0)

    def test_legacy_repeated_event_title_is_normalized_once(self):
        hid = repository.ensure_household("周八")
        now = db.now_str()
        with db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO events (title,event_type,event_date,is_own,source,note,created_at) "
                "VALUES (?,?,?,0,?,?,?)",
                ("赴周八家·赴周八家·母亲去世", "丧事", "2025-05-01",
                 "xls:out|周八|赴周八家·母亲去世|2025-05-01", "历史导入", now),
            )
            eid = cur.lastrowid
            conn.execute(
                "INSERT INTO gifts (event_id,household_id,direction,amount,tea_amount,gift_date,source,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (eid, hid, "out", 500, 0, "2025-05-01", "xls:测试#2", now),
            )

        result = db.normalize_imported_event_titles()
        self.assertEqual(result["updated"], 1)
        self.assertTrue(Path(result["backup"]).exists())
        with db.get_conn() as conn:
            event = conn.execute("SELECT title,source FROM events WHERE id=?", (eid,)).fetchone()
        self.assertEqual(event["title"], "赴周八家·母亲去世")
        self.assertEqual(event["source"], "xls:out|周八|母亲去世|2025-05-01")
        self.assertEqual(db.normalize_imported_event_titles()["updated"], 0)

    def test_default_password_is_reported_and_change_requires_relogin(self):
        user = db.verify_login("admin", "123456")
        self.assertTrue(user["password_is_default"])
        token = db.create_session(user["id"])
        self.assertTrue(db.user_by_token(token)["password_is_default"])

        with self.assertRaises(ValueError):
            db.change_password(user["id"], "123456", "")
        self.assertTrue(db.change_password(user["id"], "123456", "1"))
        self.assertIsNone(db.user_by_token(token))
        user = db.verify_login("admin", "1")
        self.assertIsNotNone(user)
        self.assertFalse(user["password_is_default"])

    def test_expired_session_is_rejected(self):
        user = db.verify_login("admin", "123456")
        token = db.create_session(user["id"])
        with db.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET created_at='2000-01-01 00:00:00' WHERE token=?", (token,)
            )
        self.assertIsNone(db.user_by_token(token))

    def test_manual_backup_can_restore_business_data_and_keeps_current_account(self):
        hid = repository.ensure_household("恢复测试户")
        eid = repository.create_own_event("恢复测试事件", "寿宴", "2025-06-01", None, None)
        repository.add_gift(hid, "in", 700, 0, "2025-06-01", eid, None, None)
        manual_path = Path(db.backup_db("manual"))
        filename = manual_path.name
        self.assertIn("ledger_manual_", filename)

        user = db.verify_login("admin", "123456")
        self.assertTrue(db.change_password(user["id"], "123456", "restore88"))
        user = db.verify_login("admin", "restore88")
        token = db.create_session(user["id"])

        extra_hid = repository.ensure_household("备份后多出的户")
        repository.add_gift(extra_hid, "out", 900, 0, "2025-07-01", None, "结婚", None, reason="结婚")
        self.assertEqual(repository.existing_gift_count(), 2)

        result = db.restore_backup(filename)
        self.assertEqual(result["restored"], {"gifts": 1, "events": 1, "households": 1})
        self.assertTrue((db.BACKUP_DIR / result["safety_backup"]).exists())
        self.assertTrue((db.BACKUP_DIR / result["restored_backup"]).exists())
        self.assertEqual(repository.existing_gift_count(), 1)
        self.assertIsNotNone(db.user_by_token(token))
        self.assertTrue(db.verify_login("admin", "restore88")["password_is_default"] is False)
        self.assertNotIn("多出的户", [p["name"] for p in repository.person_summary()])

    def test_only_manual_backup_can_be_deleted_from_backup_center(self):
        manual = Path(db.backup_db("manual"))
        auto = Path(db.backup_db("auto"))
        with self.assertRaisesRegex(ValueError, "只能手动删除手动备份"):
            db.delete_manual_backup(auto.name)
        self.assertTrue(auto.exists())
        result = db.delete_manual_backup(manual.name)
        self.assertEqual(result["filename"], manual.name)
        self.assertFalse(manual.exists())

    def test_event_date_can_update_linked_gifts_and_rename_syncs_event_title(self):
        hid = repository.ensure_household("旧名字")
        eid = repository.create_own_event("家庭聚会", "其他", "2025-01-01", None, None)
        repository.add_gift(hid, "in", 500, 0, "2025-01-01", eid, None, None)
        self.assertTrue(repository.update_event(eid, "家庭聚会", "其他", "2025-02-02", None, True))
        self.assertEqual(repository.event_detail(eid)["gifts"][0]["date"], "2025-02-02")

        out_gid = repository.add_gift(
            hid, "out", 300, 0, "2025-03-03", None, "结婚", None, reason="结婚"
        )
        result = repository.rename_household(hid, "新名字")
        self.assertEqual(result["new_name"], "新名字")
        events = repository.event_list()
        self.assertIn("赴新名字家·结婚", [e["title"] for e in events])
        gift = repository.person_detail(hid)["gifts"]
        self.assertTrue(any(g["id"] == out_gid for g in gift))

    def test_direction_and_event_must_match(self):
        hid = repository.ensure_household("方向测试")
        eid = repository.create_own_event("我家办事", "婚嫁", "2025-01-01", None, None)
        gid = repository.add_gift(hid, "in", 500, 0, "2025-01-01", eid, None, None)
        with self.assertRaisesRegex(ValueError, "应记为收到"):
            repository.update_gift(gid, "out", 500, 0, "2025-01-01", None, eid)
        with self.assertRaisesRegex(ValueError, "没有找到对应的事件"):
            repository.update_gift(gid, "in", 500, 0, "2025-01-01", None, 999999)

    def test_recent_records_and_login_rate_limit_helpers(self):
        hid = repository.ensure_household("最近记录")
        repository.add_gift(hid, "out", 500, 0, "2025-06-01", None, "较新记录", None, reason="较新记录")
        repository.add_gift(hid, "out", 300, 0, "2025-05-01", None, "较早记录", None, reason="较早记录")
        self.assertEqual(repository.recent_gifts(5)[0]["name"], "最近记录")
        self.assertEqual(repository.recent_gifts(5)[0]["date"], "2025-06-01")

        key = "rate-limit-test"
        app_main._clear_login_failures(key)
        for _ in range(app_main._LOGIN_MAX_FAILURES):
            app_main._record_login_failure(key)
        self.assertGreater(app_main._login_retry_after(key), 0)
        app_main._clear_login_failures(key)
        self.assertEqual(app_main._login_retry_after(key), 0)

    def test_daily_outgoing_gifts_include_each_gift_but_not_receipts(self):
        zhang = repository.ensure_household("张三")
        li = repository.ensure_household("李四")
        repository.add_gift(zhang, "out", 500, 100, "2025-06-01", None, "结婚", None, reason="结婚")
        repository.add_gift(zhang, "out", 300, 0, "2025-05-01", None, "乔迁", None, reason="乔迁")
        repository.add_gift(li, "in", 800, 0, "2025-07-01", None, "做寿", None)

        gifts = repository.outgoing_gifts()
        self.assertEqual(len(gifts), 2)
        self.assertTrue(all(g["name"] == "张三" for g in gifts))
        self.assertEqual([g["date"] for g in gifts], ["2025-06-01", "2025-05-01"])
        self.assertEqual([g["total"] for g in gifts], [600, 300])

    def test_event_list_includes_highest_and_lowest_single_gift_people(self):
        zhang = repository.ensure_household("张三")
        li = repository.ensure_household("李四")
        wang = repository.ensure_household("王五")
        eid = repository.create_own_event("儿子结婚", "婚嫁", "2025-08-01", None, None)
        repository.add_gift(zhang, "in", 300, 0, "2025-08-01", eid, None, None)
        repository.add_gift(li, "in", 500, 100, "2025-08-01", eid, None, None)
        repository.add_gift(wang, "in", 500, 0, "2025-08-01", eid, None, None)

        event = next(e for e in repository.event_list() if e["id"] == eid)
        self.assertEqual(event["cnt"], 3)
        self.assertEqual(event["amt"], 1400)
        self.assertEqual(event["high_amount"], 600)
        self.assertEqual(event["high_hid"], li)
        self.assertEqual(event["high_name"], "李四")
        self.assertEqual(event["low_amount"], 300)
        self.assertEqual(event["low_hid"], zhang)
        self.assertEqual(event["low_name"], "张三")

    def test_about_metadata_and_local_wechat_qr(self):
        self.assertEqual(app_info.APP_NAME, "家庭随礼帐簿")
        self.assertEqual(app_info.APP_VERSION, "1.2.0")
        self.assertEqual(app_info.DEVELOPER, "爱星仔")
        self.assertEqual(app_info.CONTACT_EMAIL, "lxdyd01@gmail.com")
        self.assertEqual(app_info.CONTACT_QQ, "4566317")
        self.assertTrue(app_info.HOMEPAGE.startswith("https://github.com/"))
        qr = Path(db.__file__).resolve().parent / "static" / "support" / "wechat-pay.png"
        self.assertTrue(qr.exists())
        self.assertGreater(qr.stat().st_size, 10_000)

    def test_bottom_sheet_has_android_12_scroll_fallbacks(self):
        html = (Path(db.__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("max-height:92vh;max-height:92dvh", html)
        self.assertIn("-webkit-overflow-scrolling:touch", html)
        self.assertIn("overscroll-behavior:contain", html)
        self.assertIn("touch-action:pan-y", html)

    def test_large_text_layout_does_not_double_scale_or_split_amounts(self):
        html = (Path(db.__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        activity = (Path(db.__file__).resolve().parent.parent / "android/app/src/main/java/com/renqing/ledger/MainActivity.kt").read_text(encoding="utf-8")
        self.assertIn("calc(18px + env(safe-area-inset-top))", html)
        self.assertIn("html.senior .receive-stats{display:grid;grid-template-columns:repeat(2", html)
        self.assertIn("html.senior .outgoing-summary{display:block}", html)
        self.assertIn("html.system-large-text .receive-stats{display:grid;grid-template-columns:repeat(2", html)
        self.assertIn("html.system-large-text .outgoing-summary{display:block}", html)
        self.assertIn("window.Android.fontScale", html)
        self.assertIn(".receive-stat strong{display:inline", html)
        self.assertIn("white-space:nowrap", html)
        self.assertIn("fun fontScale(): Float", activity)

    def test_login_form_submits_from_enter_and_password_length_is_not_required(self):
        html = (Path(db.__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<form id="loginForm">', html)
        self.assertIn("$('loginForm').addEventListener('submit'", html)
        self.assertNotIn("新密码至少需要 8 位", html)
        self.assertNotIn("至少 8 位", html)

    def test_person_cards_use_short_balance_labels_and_show_full_name(self):
        html = (Path(db.__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("if(net>0) return '我多随了'", html)
        self.assertIn("if(net<0) return '他多送了'", html)
        self.assertIn("return '持平'", html)
        self.assertNotIn(".person-name{font-size:16px;font-weight:750;overflow:hidden", html)
        self.assertIn("p.net!==0?`<strong>${fmtMoney(p.net)}</strong>`:''", html)

    def test_export_summary_uses_short_balance_labels(self):
        gave_more = repository.ensure_household("多随测试")
        received_more = repository.ensure_household("多收测试")
        equal = repository.ensure_household("持平测试")
        repository.add_gift(gave_more, "out", 500, 0, "2025-01-01", None, None, None)
        repository.add_gift(received_more, "in", 300, 0, "2025-01-01", None, None, None)
        repository.add_gift(equal, "out", 200, 0, "2025-01-01", None, None, None)
        repository.add_gift(equal, "in", 200, 0, "2025-01-01", None, None, None)
        workbook, _ = exporter.build_workbook({})
        ws = load_workbook(BytesIO(workbook.getvalue()), data_only=True)["往来汇总"]
        meanings = {row[0]: row[4] for row in ws.iter_rows(min_row=2, values_only=True)}
        self.assertEqual(meanings["多随测试"], "我多随了")
        self.assertEqual(meanings["多收测试"], "他多送了")
        self.assertEqual(meanings["持平测试"], "持平")
        self.assertEqual(ws.cell(1, 2).value, "我随礼合计")
        self.assertEqual(ws.cell(1, 3).value, "收礼合计")

    def test_home_cover_uses_receiving_and_gift_money_summary(self):
        html = (Path(db.__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<title>家庭随礼帐簿</title>", html)
        self.assertIn('class="home-cover"', html)
        self.assertIn('class="ledger-total receive"', html)
        self.assertIn('class="ledger-total give"', html)
        self.assertIn("收礼比随礼多", html)
        self.assertIn("随礼比收礼多", html)
        self.assertIn("收礼与随礼持平", html)
        self.assertIn("还没有记下第一笔人情", html)

    def test_event_page_has_receiving_and_daily_outgoing_views(self):
        html = (Path(db.__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-event-tab="own">我家收礼', html)
        self.assertIn('data-event-tab="outgoing">日常随礼', html)
        self.assertIn("我家收礼总金额", html)
        self.assertNotIn("查看明细 ›", html)
        self.assertIn("收礼明细", html)
        self.assertIn("<small>最高：</small>", html)
        self.assertIn("<small>最低：</small>", html)
        self.assertIn("<small>平均：</small>", html)
        self.assertIn("<small>总额：</small>", html)
        self.assertNotIn("receive-stat-person", html)
        self.assertIn('data-event-range="all">全部', html)
        self.assertIn('data-event-range="year">近一年', html)
        self.assertIn('data-event-range="month">近一月', html)

    def test_short_header_and_compact_money_row(self):
        html = (Path(db.__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<h1>随礼帐簿</h1>", html)
        self.assertIn("<title>家庭随礼帐簿</title>", html)
        self.assertIn('<span class="cover-kicker"><span class="cover-seal" aria-hidden="true">礼</span>家庭随礼帐簿</span>', html)
        self.assertIn(".sub{color:var(--muted);font-size:13px;margin:0;white-space:nowrap}", html)
        self.assertIn("grid-template-columns:minmax(0,5fr) minmax(0,2fr)", html)
        self.assertEqual(html.count('class="money-row"'), 3)
        self.assertEqual(html.count("<label>礼金金额</label>"), 3)
        self.assertEqual(html.count("<label>茶钱</label>"), 3)
        self.assertNotIn("茶钱（元，选填）", html)


if __name__ == "__main__":
    unittest.main()
