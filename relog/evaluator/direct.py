import argparse
import json
from pathlib import Path

from .base_evaluator import BaseEvaluator, calculate_statistics
from .utils import case_key, evaluation_inputs, evaluation_paths


def _prepare_items(to_be_evaluated_data, ground_truth_dict):
	compilation_failed_count = 0
	generation_failed_count = 0
	to_be_evaluated_items = []
	log_counts = []

	for item in to_be_evaluated_data:
		final_data = item.get("final_data", {})
		refined_code = final_data.get("instrumented_code")
		runtime_logs = final_data.get("runtime_logs", "")
		run_status = final_data.get("normalized_status")
		is_compilation_failed = run_status == "compile_failed"

		if is_compilation_failed:
			compilation_failed_count += 1
			continue
		if (
			"error" in final_data
			or not refined_code
			or run_status not in {"compile_success", "runtime_error", "test_timeout"}
		):
			generation_failed_count += 1
			continue

		meta = item["metadata"]
		truth = ground_truth_dict[case_key(meta)]
		batch_item = {
			"jira_id": meta["jira_id"],
			"commit_hash": meta["commit_hash"],
			"log": runtime_logs,
			"code_to_be_detected": refined_code,
			"code_to_be_repaired": truth["buggy_code"],
			"ground_truth_bug_desc": truth["bug_description"],
			"ground_truth_repair_code": truth["fixed_code"],
		}

		log_counts.append(len(final_data["instructions"]))
		to_be_evaluated_items.append(batch_item)

	return to_be_evaluated_items, log_counts, compilation_failed_count, generation_failed_count


def run_evaluation(
	input_path,
	ground_truth_path,
	result_path,
	statistics_path,
	model_name,
	verifier_model_name,
	cache,
	temperature,
	verifier_temperature,
	method_name,
	max_workers,
):
	to_be_evaluated_data, ground_truth_dict, settings = evaluation_inputs(
		input_path, ground_truth_path, indirect=False
	)
	total_count = len(to_be_evaluated_data)

	detect_and_repair_model_config = dict(
		model_name=model_name,
		temperature=temperature,
		cache=cache,
	)
	verifier_model_config = dict(
		model_name=verifier_model_name,
		temperature=verifier_temperature,
		cache=cache,
	)

	evaluator = BaseEvaluator(
		use_log=True,
		detect_and_repair_model_config=detect_and_repair_model_config,
		bug_verifier_model_config=verifier_model_config,
		repair_code_verifier_model_config=verifier_model_config,
	)

	to_be_evaluated_items, log_counts, compilation_failed_count, generation_failed_count = (
		_prepare_items(to_be_evaluated_data, ground_truth_dict)
	)

	results = evaluator.evaluate_batch(items=to_be_evaluated_items, max_workers=max_workers)

	stats = calculate_statistics(
		results=results,
		compilation_failed_count=compilation_failed_count,
		total_count=total_count,
		generation_failed_count=generation_failed_count,
	)
	stats["empty_log_count"] = sum(not item["log"] for item in to_be_evaluated_items)
	stats["avg_logging_code_number"] = sum(log_counts) / len(log_counts) if log_counts else None
	stats["method_name"] = method_name
	stats["generation"] = settings
	stats["consumer"] = evaluator.detector_and_repairer.settings
	stats["verifier"] = evaluator.bug_detection_verifier.settings

	Path(result_path).parent.mkdir(parents=True, exist_ok=True)
	Path(statistics_path).parent.mkdir(parents=True, exist_ok=True)

	with open(result_path, "w", encoding="utf-8") as f:
		json.dump(results, f, indent=4)

	with open(statistics_path, "w", encoding="utf-8") as f:
		json.dump(stats, f, indent=4)


def _build_parser():
	parser = argparse.ArgumentParser(description="Evaluate direct debugging results")
	parser.add_argument("--input-path", required=True)
	parser.add_argument("--ground-truth-path", required=True)
	parser.add_argument("--result-path", default=None)
	parser.add_argument("--statistics-path", default=None)
	parser.add_argument("--model-name", default="deepseek-v3")
	parser.add_argument("--verifier-model-name", default="deepseek-v3")
	parser.add_argument("--temperature", type=float, default=0.0)
	parser.add_argument("--verifier-temperature", type=float, default=0.0)
	parser.add_argument("--cache", action="store_true", default=True)
	parser.add_argument("--no-cache", action="store_false", dest="cache")
	parser.add_argument("--method-name", default="direct_debugging_eval")
	parser.add_argument("--max-workers", type=int, default=32)
	return parser


if __name__ == "__main__":
	args = _build_parser().parse_args()
	result_path, statistics_path = evaluation_paths(args)

	run_evaluation(
		input_path=args.input_path,
		ground_truth_path=args.ground_truth_path,
		result_path=result_path,
		statistics_path=statistics_path,
		model_name=args.model_name,
		verifier_model_name=args.verifier_model_name,
		cache=args.cache,
		temperature=args.temperature,
		verifier_temperature=args.verifier_temperature,
		method_name=args.method_name,
		max_workers=args.max_workers,
	)
