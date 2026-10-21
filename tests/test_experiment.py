import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from executor.d4j_executor.run import _check_compilation_failed
from executor.scripts.comprehensive_test_container import (
	generate_direct_cases,
	generate_indirect_cases,
)
from executor.scripts.smoke_test import validate_output
from relog import direct, indirect, pipeline
from relog.evaluator.base_evaluator import BaseEvaluator, calculate_statistics
from relog.evaluator.base_source3_evaluator import BaseSource3Evaluator
from relog.evaluator.direct import run_evaluation as evaluate_direct
from relog.evaluator.llm.verify_repair_code import CodeRepairVerifier
from relog.evaluator.utils import evaluation_inputs, localization_metrics
from relog.roles.log_sufficient_evaluator import LogSufficientEvaluator

ROOT = Path(__file__).resolve().parents[1]
DIRECT = ROOT / "datasets/direct_debugging.json"
INDIRECT = ROOT / "datasets/indirect_debugging.json"


class BenchmarkTest(unittest.TestCase):
	def test_dataset_hashes_and_case_counts(self):
		for path, size, projects, digest in [
			(DIRECT, 311, 16, "792c7a12a87b51fff0b437c1d931a5135b835745c8bf1877b7a98608a5334a38"),
			(INDIRECT, 225, 15, "053c16b98b7413c628de8210bc4558fd3b4a72cf7f6579325f3d3c51a140dca4"),
		]:
			raw = path.read_bytes()
			self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
			rows = json.loads(raw)
			self.assertEqual(len(rows), size)
			self.assertEqual(len({x["defects4j_project"] for x in rows}), projects)
			self.assertEqual(len({(x["jira_id"], x["commit_hash"]) for x in rows}), size)
			self.assertEqual(
				len({(x["defects4j_project"], x["defects4j_bug_num"]) for x in rows}), size
			)

	def test_direct_and_indirect_coverage(self):
		d = json.loads(DIRECT.read_bytes())
		i = json.loads(INDIRECT.read_bytes())
		a = generate_direct_cases(d, None)
		b = generate_indirect_cases(i, None, None)
		self.assertEqual((len(a), len(b)), (311, 256))
		self.assertEqual(
			len({(x.project, x.bug_num) for x in a} & {(x.project, x.bug_num) for x in b}), 151
		)
		self.assertTrue(all(x.method_path and x.method_signature and x.test_method for x in a + b))
		test_paths = [
			[c["file_path"].startswith(("src/test/", "test/")) for c in x["caller_methods"]]
			for x in i
		]
		self.assertEqual(
			(sum(map(sum, test_paths)), sum(map(any, test_paths)), sum(map(all, test_paths))),
			(85, 84, 77),
		)
		self.assertTrue(
			all(
				not c["runtime_logs"] and not c["code_with_logging"]
				for x in i
				for c in x["caller_methods"]
			)
		)


class ExperimentTest(unittest.TestCase):
	def setUp(self):
		scratch = ROOT / ".cache/tmp"
		scratch.mkdir(parents=True, exist_ok=True)
		workspace = tempfile.TemporaryDirectory(dir=scratch)
		self.addCleanup(workspace.cleanup)
		self.root = Path(workspace.name)
		self.data = self.root / "subset.json"
		self.results = self.root / "generation.json"
		self.data.write_text(json.dumps(json.loads(DIRECT.read_bytes())[:1]))
		[case], settings = pipeline.load_experiment(self.data, "deepseek-v3", None, 0, True, 2, 5)
		self.meta = pipeline.item_metadata(case, settings)

	def test_paper_defaults_and_fixer_model(self):
		for module in (direct, indirect):
			args = module._build_parser().parse_args([])
			self.assertEqual((args.model_name, args.max_refine_iterations), ("deepseek-v3", 5))
		_, settings = pipeline.load_experiment(self.data, "gpt-5-mini", None, 0, True, 2, 5)
		self.assertEqual(settings["compilation_fix_model_name"], "gpt-5-mini")
		self.assertNotIn("api_key", json.dumps(settings))
		with self.assertRaises(ValueError):
			pipeline.load_experiment(self.data, "deepseek-v3", None, 0, True, 2, -1)

	def test_evaluation_records_generation_and_downstream_models_separately(self):
		[case], settings = pipeline.load_experiment(self.data, "gpt-5-mini", None, 0, True, 2, 5)
		self.results.write_text(
			json.dumps(
				[
					{
						"metadata": pipeline.item_metadata(case, settings),
						"final_data": {"error": "generation failed"},
					}
				]
			)
		)
		stats_path = self.root / "statistics.json"
		evaluate_direct(
			self.results,
			self.data,
			self.root / "evaluation.json",
			stats_path,
			"deepseek-v3",
			"gpt-5-mini",
			True,
			0,
			0,
			"direct",
			1,
		)
		stats = json.loads(stats_path.read_bytes())
		self.assertEqual(stats["generation"]["model_name"], "gpt-5-mini")
		self.assertEqual(stats["consumer"]["model_name"], "deepseek-v3")
		self.assertEqual(stats["verifier"]["model_name"], "gpt-5-mini")
		self.assertIsNone(stats["verifier"]["temperature"])
		self.assertNotIn("api_key", stats_path.read_text())
		self.assertEqual(stats["generation_failed"], 1)
		self.assertEqual(stats["processed_samples"], 0)

	def test_custom_direct_target_reaches_executor_input(self):
		[case] = json.loads(self.data.read_bytes())
		case.update(
			main_method_path="Example",
			main_method_signature="void f()",
			test_methods=["T::one", "T::two"],
		)
		self.data.write_text(json.dumps([case]))
		jobs = self.root / "jobs"
		direct.process_items_concurrent(
			self.data,
			self.results,
			max_workers=1,
			code_runner_config={
				"script_file_path": str(self.root / "missing.sh"),
				"base_output_dir": str(jobs),
			},
		)
		[payload] = jobs.glob("*/input.json")
		job = json.loads(payload.read_bytes())
		self.assertEqual(job["method_path"], "Example")
		self.assertEqual(job["method_signature"], "void f()")
		self.assertEqual(job["test_method"], "T::one")
		[row] = json.loads(self.results.read_bytes())
		self.assertIn("error", row["final_data"])

	def test_failed_checkpoint_rejects_changed_model_and_dataset(self):
		row = {"metadata": self.meta, "final_data": {"error": "API failure"}}
		self.results.write_text(json.dumps([row]))
		for model in ["gpt-5-mini", "deepseek-v3"]:
			if model == "deepseek-v3":
				self.data.write_text(self.data.read_text() + "\n")
			with self.assertRaisesRegex(ValueError, "mismatch"):
				direct.process_items_concurrent(
					self.data, self.results, max_compile_fix_attempts=2, model_name=model
				)
			self.assertEqual(json.loads(self.results.read_bytes()), [row])

	def test_mixed_models_rejected_before_evaluation(self):
		self.data.write_text(json.dumps(json.loads(DIRECT.read_bytes())[:2]))
		cases, settings = pipeline.load_experiment(self.data, "deepseek-v3", None, 0, True, 2, 5)
		rows = [
			{
				"metadata": pipeline.item_metadata(case, settings),
				"final_data": {"error": "API failure"},
			}
			for case in cases
		]
		rows[1]["metadata"]["generation"] = {**settings, "model_name": "gpt-5-mini"}
		self.results.write_text(json.dumps(rows))
		with self.assertRaisesRegex(ValueError, "Mixed"):
			evaluation_inputs(self.results, self.data, indirect=False)

	def test_wrong_generation_settings_rejected(self):
		row = {"metadata": self.meta, "final_data": {"normalized_status": "runtime_error"}}
		self.results.write_text(json.dumps([row]))
		with self.assertRaisesRegex(ValueError, "mismatch"):
			direct.process_items_concurrent(
				self.data, self.results, max_compile_fix_attempts=2, max_refine_iterations=4
			)
		self.assertEqual(json.loads(self.results.read_bytes()), [row])

	def test_evaluation_requires_one_record_per_case_and_same_dataset(self):
		row = {"metadata": self.meta, "final_data": {"error": "unavailable"}}
		for rows in [[], [row, row]]:
			self.results.write_text(json.dumps(rows))
			with self.assertRaisesRegex(ValueError, "one result"):
				evaluation_inputs(self.results, self.data, indirect=False)
		self.results.write_text(json.dumps([row]))
		rows, _, _ = evaluation_inputs(self.results, self.data, indirect=False)
		self.assertEqual(rows, [row])
		self.data.write_text(self.data.read_text() + "\n")
		with self.assertRaisesRegex(ValueError, "differs"):
			evaluation_inputs(self.results, self.data, indirect=False)

	def test_exhausted_fix_budget_stops_after_last_attempt(self):
		failed = ("", "javac failed", "compile_failed")
		with (
			patch.object(
				pipeline.CodeRunner,
				"run_code",
				side_effect=[("", "assertion", "runtime_error"), failed, failed, failed],
			) as execute,
			patch.object(
				pipeline.InitialLogger, "add_initial_logging_code", return_value=("broken", [], {})
			),
			patch.object(
				pipeline.DirectCompilationFixer,
				"fix_compilation_error",
				side_effect=[("broken1", [], "first", {}), ("broken2", [], "second", {})],
			) as fix,
		):
			row = pipeline.instrument(
				self.meta, "original", "path", "signature", "test", None, None
			)
		final = row["final_data"]
		self.assertEqual((execute.call_count, fix.call_count), (4, 2))
		self.assertEqual(final["instrumented_code"], "broken2")
		self.assertEqual(final["normalized_status"], "compile_failed")
		self.assertEqual(len(final["final_compilation_fix_rounds"]), 2)
		self.assertIn("error", final)

	def test_fifth_refinement_is_executed_without_sixth_critic_call(self):
		with (
			patch.object(
				pipeline.CodeRunner, "run_code", return_value=("logs", "assertion", "runtime_error")
			) as execute,
			patch.object(
				pipeline.InitialLogger, "add_initial_logging_code", return_value=("initial", [], {})
			),
			patch.object(
				pipeline.LogSufficientEvaluator,
				"evaluate_log_sufficiency",
				return_value=(False, "insufficient", "add detail", {}),
			) as evaluate,
			patch.object(
				pipeline.LoggingCodeRefiner,
				"refine_logging_code",
				side_effect=[([], {}, f"iteration {i}", {}) for i in range(1, 6)],
			),
		):
			row = pipeline.instrument(self.meta, "original", "path", "signature", "test", 0, None)
		self.assertEqual((execute.call_count, evaluate.call_count), (7, 5))
		self.assertEqual(execute.call_args.args[2], "iteration 5")
		self.assertEqual(row["final_data"]["instrumented_code"], "iteration 5")

	def test_smoke_rejects_failure_and_missing_evidence(self):
		for status, logs, trace in [
			("test_timeout", "", ""),
			("compile_failed", "", ""),
			("success", "", ""),
			("success", "Hello World!!!", ""),
		]:
			with self.subTest(status=status, logs=logs):
				(self.root / "output.json").write_text(
					json.dumps(
						dict(
							status=status,
							message="",
							defects4j_logs="",
							buggy_code_runtime_logs=logs,
							exception_stack_trace=trace,
						)
					)
				)
				with self.assertRaises(RuntimeError):
					validate_output(self.root)

	def test_compiler_diagnostic_required(self):
		self.assertFalse(_check_compilation_failed("BUILD FAILED\nCould not resolve dependencies"))
		self.assertTrue(
			_check_compilation_failed("[exec] /work/Test.java:42: error: cannot find symbol")
		)

	def test_no_exception_is_success(self):
		outcome, _ = pipeline.CodeRunner._build_execution_outcome("success", "", "")
		critic = LogSufficientEvaluator.__new__(LogSufficientEvaluator)
		self.assertEqual(critic._classify_outcome(outcome), "success")


class EvaluationTest(unittest.TestCase):
	def test_textually_identical_patch_uses_exact_criterion(self):
		verifier = CodeRepairVerifier.__new__(CodeRepairVerifier)
		result = verifier.verify("buggy", "diagnosis", "int f(){return 1;}", "int f(){return 1;}")
		self.assertTrue(result["is_correct"])
		self.assertEqual(result["criterion"], "textual_identity")
		self.assertNotIn("confidence", result)

	def test_full_precision_from_integer_counts(self):
		metrics = localization_metrics(13, 7, 3, 0)
		self.assertEqual(metrics["precision"], 3 / 7)
		self.assertEqual(metrics["recall"], 3 / 13)
		self.assertEqual(metrics["f1"], 6 / 20)
		self.assertIsNone(localization_metrics(1, 0, 0, 0)["precision"])

	def test_failed_repair_preserves_detection_and_full_denominator(self):
		evaluator = BaseEvaluator.__new__(BaseEvaluator)
		evaluator.detector_and_repairer = Mock()
		evaluator.detector_and_repairer.detect.return_value = {"has_bug": True, "bugs": "issue"}
		evaluator.detector_and_repairer.repair.side_effect = ConnectionError("unavailable")
		evaluator.bug_detection_verifier = Mock()
		evaluator.bug_detection_verifier.verify.return_value = {"is_correct": True}
		record = evaluator.evaluate_item("log", "code", "source", "reference", "fixed")
		self.assertIn("repair", record["stage_errors"])
		stats = calculate_statistics(
			[{"results": {"with_log": record}}], 1, 3, generation_failed_count=1
		)
		self.assertEqual(stats["automatic_localization"]["recall"], 1 / 3)
		self.assertEqual(stats["repair"]["failed"], 1)

	def test_direct_missing_verdict_is_distinct_from_rejection(self):
		prediction = {
			"detection": {"has_bug": True},
			"repair": {"attempted": True, "repaired_code": "int f() { return 1; }"},
		}
		rows = [
			{"results": {"with_log": {**prediction, "bug_verification": verdict}}}
			for verdict in [None, {"is_correct": False}]
		]
		stats = calculate_statistics(rows, 0, 2)
		self.assertEqual(stats["bug_verification"]["unverified"], 1)
		self.assertEqual(stats["bug_verification"]["incorrect"], 1)
		self.assertIsNone(stats["automatic_localization"]["f1"])
		self.assertEqual(stats["repair"]["generated"], 2)
		self.assertEqual(stats["repair_verification"]["correct"], 0)
		self.assertEqual(stats["repair_verification"]["unverified"], 2)

	def test_negative_detection_never_sent_to_verifier(self):
		evaluator = BaseEvaluator.__new__(BaseEvaluator)
		evaluator.detector_and_repairer = Mock()
		evaluator.detector_and_repairer.detect.return_value = {"has_bug": False, "bugs": ""}
		evaluator.bug_detection_verifier = Mock()
		result = evaluator.evaluate_item("log", "code", "source", "reference", "fixed")
		evaluator.bug_detection_verifier.verify.assert_not_called()
		self.assertIsNone(result["bug_verification"])
		self.assertFalse(result["repair"]["attempted"])

	def test_indirect_verification_failure_keeps_prediction(self):
		evaluator = BaseSource3Evaluator.__new__(BaseSource3Evaluator)
		evaluator.detector = Mock()
		evaluator.detector.detect_with_general_logs.return_value = {
			"has_bug": True,
			"bugs": "issue",
		}
		evaluator.bug_verifier = Mock()
		evaluator.bug_verifier.verify.side_effect = ConnectionError("unavailable")
		row = evaluator.evaluate_item("signature", [{"runtime_log": "log"}], "reference", "source")
		self.assertTrue(row["detection"]["has_bug"])
		self.assertIn("bug_verification", row["stage_errors"])
		from relog.evaluator.base_source3_evaluator import (
			calculate_statistics as indirect_statistics,
		)

		stats = indirect_statistics([row], 1, 0)
		metrics = stats["automatic_localization"]
		self.assertEqual(metrics["unverified"], 1)
		for key in ["precision", "recall", "f1"]:
			self.assertIsNone(metrics[key])
