import argparse
import concurrent.futures
from pathlib import Path

from tqdm import tqdm

from .pipeline import (
	DEFAULT_ITERATIONS,
	DEFAULT_MODEL,
	error_details,
	instrument,
	item_metadata,
	load_experiment,
)
from .utils import save_checkpoint


def process_items_concurrent(
	data_path="datasets/indirect_debugging.json",
	output_path="results/indirect_debugging_results.json",
	max_workers=8,
	model_name=DEFAULT_MODEL,
	compilation_fix_model_name=None,
	temperature=0,
	cache=True,
	max_compile_fix_attempts=5,
	max_refine_iterations=DEFAULT_ITERATIONS,
	code_runner_config=None,
):
	Path(output_path).parent.mkdir(parents=True, exist_ok=True)

	dataset, settings = load_experiment(
		data_path,
		model_name,
		compilation_fix_model_name,
		temperature,
		cache,
		max_compile_fix_attempts,
		max_refine_iterations,
	)

	print(f"📊 Total items in dataset: {len(dataset)}")

	total_tasks = sum(len(item["caller_methods"]) for item in dataset)
	print(f"📊 Total caller methods to process: {total_tasks}")

	aggregated_results = {}

	with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
		future_to_info = {}
		for item in dataset:
			item_key = (item["defects4j_project"], item["defects4j_bug_num"])

			metadata = item_metadata(item, settings)
			callers = item["caller_methods"]
			aggregated_results[item_key] = {
				"metadata": {**metadata, "total_caller_methods": len(callers)},
				"caller_methods_results": [],
			}
			for cm_index, cm in enumerate(callers):
				future = executor.submit(
					instrument,
					metadata,
					cm["code"],
					cm["file_path"],
					cm["signature"],
					item["trigger_test_methods"][0],
					cm_index,
					code_runner_config,
				)
				future_to_info[future] = {
					"item_key": item_key,
					"caller_method_index": cm_index,
					"bug_id": f"{item['defects4j_project']}-{item['defects4j_bug_num']}",
					"method_signature": cm["signature"],
				}

		failed = 0

		with tqdm(total=total_tasks, desc="Processing caller methods") as pbar:
			for future in concurrent.futures.as_completed(future_to_info):
				info = future_to_info[future]
				item_key = info["item_key"]
				bug_id = info["bug_id"]

				try:
					result = future.result()
				except Exception as exc:
					result = {"final_data": error_details(exc)}
				aggregated_results[item_key]["caller_methods_results"].append(
					{
						"caller_method_index": info["caller_method_index"],
						"method_signature": info["method_signature"],
						"result": result,
					}
				)
				error = "error" in result["final_data"]
				failed += int(error)
				pbar.set_postfix_str(
					f"{'Failed' if error else 'Completed'} {bug_id} - Method {info['caller_method_index'] + 1}"
				)
				pbar.update(1)

	results = list(aggregated_results.values())
	for row in results:
		row["caller_methods_results"].sort(key=lambda c: c["caller_method_index"])

	print(f"\n💾 Saving results to {output_path}...")
	save_checkpoint(output_path, results)

	print(f"\n{'=' * 60}")
	print("Indirect generation finished")
	print(f"{'=' * 60}")
	print(f"Total items: {len(results)}")
	print(f"Total caller methods processed: {total_tasks}")
	print(f"Successfully processed: {total_tasks - failed}")
	print(f"Failed: {failed}")
	print(f"Results saved to: {output_path}")
	print(f"{'=' * 60}\n")


def _build_parser():
	parser = argparse.ArgumentParser(description="ReLog indirect debugging")
	parser.add_argument("--data-path", default="datasets/indirect_debugging.json")
	parser.add_argument(
		"--output-path",
		default="results/indirect_debugging_results.json",
	)
	parser.add_argument("--max-workers", type=int, default=8)
	parser.add_argument("--model-name", default=DEFAULT_MODEL)
	parser.add_argument("--compilation-fix-model-name", help="Defaults to --model-name")
	parser.add_argument("--temperature", type=float, default=0)
	parser.add_argument("--cache", action="store_true", default=True)
	parser.add_argument("--no-cache", action="store_false", dest="cache")
	parser.add_argument("--max-compile-fix-attempts", type=int, default=5)
	parser.add_argument("--max-refine-iterations", type=int, default=DEFAULT_ITERATIONS)
	parser.add_argument("--runner-base-output-dir", default=None)
	parser.add_argument("--runner-source3-output-dir", default=None)
	parser.add_argument("--runner-script-path", default=None)
	parser.add_argument("--runner-working-dir", default=None)
	return parser


if __name__ == "__main__":
	args = _build_parser().parse_args()
	runner_config = {
		"base_output_dir": args.runner_base_output_dir,
		"source3_output_dir": args.runner_source3_output_dir,
		"script_file_path": args.runner_script_path,
		"working_dir_path": args.runner_working_dir,
	}
	if not any(runner_config.values()):
		runner_config = None

	process_items_concurrent(
		data_path=args.data_path,
		output_path=args.output_path,
		max_workers=args.max_workers,
		model_name=args.model_name,
		compilation_fix_model_name=args.compilation_fix_model_name,
		temperature=args.temperature,
		cache=args.cache,
		max_compile_fix_attempts=args.max_compile_fix_attempts,
		max_refine_iterations=args.max_refine_iterations,
		code_runner_config=runner_config,
	)
