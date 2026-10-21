import argparse
import json
from pathlib import Path

from .base_source3_evaluator import (
	BaseSource3Evaluator,
	calculate_statistics,
)
from .utils import case_key, evaluation_inputs, evaluation_paths


def _prepare_items(feedback_data, ground_truth_mapping):
	to_be_evaluated_items = []
	compile_failed_count = 0
	total_caller_count = 0
	generation_failed_count = 0
	log_counts = []

	for item in feedback_data:
		meta = item["metadata"]
		jira_id = meta["jira_id"]
		commit_hash = meta["commit_hash"]
		gt = ground_truth_mapping[case_key(meta)]

		caller_code_snippet_2_log_map = []
		for caller_method in item.get("caller_methods_results", []):
			final_data = caller_method.get("result", {}).get("final_data", {})
			code_with_logging = final_data.get("instrumented_code")
			runtime_logs = final_data.get("runtime_logs", "")

			total_caller_count += 1
			if final_data.get("normalized_status") == "compile_failed":
				compile_failed_count += 1
				continue
			if (
				"error" in final_data
				or not code_with_logging
				or final_data.get("normalized_status")
				not in {"compile_success", "runtime_error", "test_timeout"}
			):
				generation_failed_count += 1
				continue

			log_counts.append(len(final_data["instructions"]))
			caller_code_snippet_2_log_map.append(
				{
					"caller_code_snippet": code_with_logging,
					"runtime_log": runtime_logs,
				}
			)

		to_be_evaluated_items.append(
			{
				"metadata": {
					"defects4j_bug_num": meta["defect4j_bug_num"],
					"defects4j_project": meta["defect4j_project"],
					"jira_id": jira_id,
					"commit_hash": commit_hash,
				},
				"blackbox_method_signature": gt["signature"],
				"caller_code_snippet_2_log_map": caller_code_snippet_2_log_map,
				"ground_truth_bug_desc": gt["bug_description"],
				"buggy_code": gt["code"],
			}
		)

	return (
		to_be_evaluated_items,
		log_counts,
		total_caller_count,
		compile_failed_count,
		generation_failed_count,
	)


def run_evaluation(
	input_path,
	ground_truth_path,
	result_path,
	statistics_path,
	detect_model_name,
	verify_model_name,
	temperature,
	verify_temperature,
	cache,
	max_workers,
):
	feedback_data, ground_truth_mapping, settings = evaluation_inputs(
		input_path, ground_truth_path, indirect=True
	)

	detect_model_config = {
		"model_name": detect_model_name,
		"temperature": temperature,
		"cache": cache,
	}
	verify_model_config = {
		"model_name": verify_model_name,
		"temperature": verify_temperature,
		"cache": cache,
	}

	evaluator = BaseSource3Evaluator(
		detect_model_config=detect_model_config,
		verify_model_config=verify_model_config,
	)

	(
		to_be_evaluated_items,
		log_counts,
		total_caller_count,
		compile_failed_count,
		generation_failed_count,
	) = _prepare_items(feedback_data, ground_truth_mapping)

	results = evaluator.evaluate_batch(to_be_evaluated_items, max_workers=max_workers)

	statistics = calculate_statistics(results, total_caller_count, compile_failed_count)
	statistics["generation_failed_count"] = generation_failed_count
	statistics["empty_log_count"] = sum(
		not caller["runtime_log"]
		for item in to_be_evaluated_items
		for caller in item["caller_code_snippet_2_log_map"]
	)
	statistics["logging_code_count"] = log_counts
	statistics["avg_logging_code_per_caller"] = (
		sum(log_counts) / len(log_counts) if log_counts else None
	)
	statistics["generation"] = settings
	statistics["consumer"] = evaluator.detector.settings
	statistics["verifier"] = evaluator.bug_verifier.settings

	Path(result_path).parent.mkdir(parents=True, exist_ok=True)
	Path(statistics_path).parent.mkdir(parents=True, exist_ok=True)

	with open(result_path, "w", encoding="utf-8") as f:
		json.dump(results, f, indent=4)

	with open(statistics_path, "w", encoding="utf-8") as f:
		json.dump(statistics, f, indent=4)


def _build_parser():
	parser = argparse.ArgumentParser(description="Evaluate indirect debugging results")
	parser.add_argument("--input-path", required=True)
	parser.add_argument("--ground-truth-path", required=True)
	parser.add_argument("--result-path", default=None)
	parser.add_argument("--statistics-path", default=None)
	parser.add_argument("--detect-model-name", default="deepseek-v3")
	parser.add_argument("--verify-model-name", default="deepseek-v3")
	parser.add_argument("--temperature", type=float, default=0.0)
	parser.add_argument("--verify-temperature", type=float, default=0.0)
	parser.add_argument("--cache", action="store_true", default=True)
	parser.add_argument("--no-cache", action="store_false", dest="cache")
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
		detect_model_name=args.detect_model_name,
		verify_model_name=args.verify_model_name,
		temperature=args.temperature,
		verify_temperature=args.verify_temperature,
		cache=args.cache,
		max_workers=args.max_workers,
	)
