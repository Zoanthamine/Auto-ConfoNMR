"""Report presentation only. Small exported fixtures exercise the public HTML writer."""
import json
from pathlib import Path
import tempfile
import unittest

import diagnostic_report as dr


class DisplayTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(temp) / "single"
        self.folder.mkdir()

    def save(self, name, **record):
        (self.folder / (name + ".json")).write_text(json.dumps(record), encoding="utf8")

    def page(self, **metadata):
        return dr.build(self.folder, report=metadata).read_text(encoding="utf8").split("<script>")[0]

    def test_existing_prediction_is_not_an_incomplete_comparison(self):
        self.save("prediction_status", waiting="已选择纯预测，未读取实验资料。")
        self.save("comparison_status", needed=[])
        page = self.page()
        self.assertIn("纯预测", page.split("</header>")[0])
        for phrase in ("unknown", "03_compare.sh", "领跑候选", "暂无可用排名", "位点误差",
                       'id="step2"', "实验数据未齐", 'data-export-table="rankings"'):
            self.assertNotIn(phrase, page)
        self.assertIn("未读取实验资料", page)

    def test_explicit_prediction_uses_flag_and_preserves_warnings(self):
        self.save("prediction_status", prediction=True, shift_status="theory_only")
        self.save("comparison_status", conformer_risk_warnings=["批次覆盖不足"])
        page = self.page()
        self.assertIn("纯预测", page.split("</header>")[0])
        self.assertIn("批次覆盖不足", page)
        self.assertEqual(page.count("批次覆盖不足"), 1)
        self.assertNotIn("当前未发现置顶风险记录", page)
        self.assertNotIn("实验谱逐一", page)

    def test_preview_ignores_stale_scoring_and_legacy_message(self):
        self.save("prediction_status", prediction=False, shift_status="assignment_required",
                  waiting="已选择纯预测，未读取实验资料。")
        (self.folder / "v5_candidates.csv").write_text("candidate,method\nA,NMR_fast\n", encoding="utf8")
        page = self.page()
        self.assertIn("尚缺原子归属", page)
        self.assertNotIn("纯预测", page)
        self.assertNotIn("v5-scores", page)

    def test_ecd_table_follows_its_own_pairing(self):
        import html
        row = dict(method="01", model="test", min_nm=190, max_nm=400, shortwave_warning=True,
                   root_edge_nm=205, n=10, raw_r=0.75, display_shift_nm=1, display_r=None, scan_shift_nm=None)
        group = dict(status="仅理论谱", metrics=[row])
        meta = dict(modules=dict(ecd_solvent="methanol", ecd_states=50),
                    settings=dict(ecd_gauge="length", ecd_fwhm_ev=0.35, ecd_energy_scale=1),
                    comparison=dict(A=group), experiment_status="theory_only")
        for state in ["theory_only", "unpaired_for_sample", "paired_experiment"]:
            meta["experiment_status"] = state
            if state == "paired_experiment":
                group["status"] = "需复核"
            body = dr._ecd_report_detail(meta, html.escape)
            self.assertIn("需复核 205.0 nm", body)
            self.assertIn("190–400", body)
            for text in ["原始 r", "实验峰", "+0.750", "Δλ"]:
                self.assertEqual(text in body, state == "paired_experiment")

    def test_pending_assignment_is_distinct_from_prediction(self):
        self.save("prediction_status", prediction=False, shift_status="assignment_required",
                  waiting="已有实验峰表，尚缺原子归属。")
        page = self.page()
        self.assertIn("待补归属", page.split("</header>")[0])
        self.assertIn("已有实验峰表", page)
        for phrase in ("纯预测", "03_compare.sh", "领跑候选", "未读取实验资料"):
            self.assertNotIn(phrase, page)

    def test_old_waiting_and_missing_status_do_not_invent_explicit_prediction(self):
        self.assertIn("未记录", self.page().split("</header>")[0])
        self.save("prediction_status", waiting="未找到实验核磁位移表。")
        page = self.page()
        self.assertIn("未提供实验位移", page.split("</header>")[0])
        self.assertNotIn("纯预测", page)
        self.save("prediction_status", prediction=False, shift_status="disabled")
        self.assertIn("未启用位移比较", self.page().split("</header>")[0])

    def test_paired_result_supersedes_old_preview_marker(self):
        self.save("prediction_status", prediction=True, waiting="已选择纯预测，未读取实验资料。")
        for key, label in [("explicit_assignments", "已提供归属"), ("auto_sorted_unassigned", "自动排序"),
                           ("demo_preview", "演示预览")]:
            with self.subTest(key=key):
                self.save("comparison_results", assignment_mode=key)
                page = self.page()
                self.assertIn(label, page.split("</header>")[0])
                self.assertNotIn("纯预测", page)
                self.assertNotIn("未读取实验资料", page)

    def test_title_and_future_mode_are_safe_and_source_path_stays_local(self):
        self.save("comparison_results", assignment_mode="<new>")
        for source in ("/private/long/releases/abc", r"C:\Users\private\report"):
            with self.subTest(source=source):
                page = self.page(sample="S<1>", source=source)
                self.assertIn("S&lt;1&gt;", page)
                self.assertNotIn("<new>", page)
                self.assertNotIn(source, page)
                self.assertIn("配套文件", page)
        self.assertIn("published", self.page(source="published"))

    def test_spectra_instructions_follow_the_available_plot_types(self):
        folder = self.folder / "module_exports/spectra"
        folder.mkdir(parents=True)
        (folder / "A_NMR_fast_1H_simulated.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><rect width="5" height="5"/></svg>',
            encoding="utf8")
        page = self.page()
        self.assertIn('id="spectra"', page)
        self.assertNotIn("单候选 vs 实验谱", page)
        self.assertIn("模拟谱", page)
