import argparse
import concurrent.futures
import json
import os
from pathlib import Path

from tqdm import tqdm

from .pipeline import (
	DEFAULT_ITERATIONS,
	DEFAULT_MODEL,
	check_direct_target,
	error_details,
	instrument,
	item_metadata,
	load_experiment,
)
from .utils import save_checkpoint


def process_items_concurrent(
	data_path="datasets/direct_debugging.json",
	output_path="results/direct_debugging_results.json",
	max_workers=2,
	save_interval=5,
	model_name=DEFAULT_MODEL,
	compilation_fix_model_name=None,
	temperature=0,
	cache=True,
	max_compile_fix_attempts=5,
	max_refine_iterations=DEFAULT_ITERATIONS,
	code_runner_config=None,
):
	if save_interval <= 0:
		raise ValueError("save_interval must be positive")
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

	processed_ids = set()
	results = []

	if os.path.exists(output_path):
		print(f"📂 Loading checkpoint from {output_path}")
		with open(output_path, "r", encoding="utf-8") as f:
			checkpoint = json.load(f)
		seen = set()
		expected = {(x["defects4j_project"], x["defects4j_bug_num"]): x for x in dataset}
		for row in checkpoint:
			meta = row["metadata"]
			key = (meta["defect4j_project"], meta["defect4j_bug_num"])
			if key not in expected or key in seen:
				raise ValueError(f"Unexpected or duplicate checkpoint case: {key}")
			if any(meta.get(k) != v for k, v in item_metadata(expected[key], settings).items()):
				raise ValueError(
					f"Checkpoint settings or dataset mismatch at {key}. Use a separate --output-path."
				)
			seen.add(key)
			if "error" in row["final_data"]:
				continue
			check_direct_target(row, expected[key], settings)
			if row["final_data"]["normalized_status"] not in {
				"compile_success",
				"runtime_error",
				"test_timeout",
			}:
				raise ValueError(f"Unexpected checkpoint status at {key}")
			results.append(row)
			processed_ids.add(key)
		print(f"   ✅ Loaded {len(processed_ids)} successful items; failed items will be retried")
	else:
		print("📝 No checkpoint found. Starting from scratch.")

	items_to_process = [
		item
		for item in dataset
		if (item["defects4j_project"], item["defects4j_bug_num"]) not in processed_ids
	]

	if not items_to_process:
		print("✅ All items already processed!")
		return

	print(f"🔄 Processing {len(items_to_process)} remaining items...")
	print(f"   Already done: {len(processed_ids)}")
	print(f"   Remaining: {len(items_to_process)}")

	with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
		future_to_item = {}
		for item in items_to_process:
			future = executor.submit(
				instrument,
				item_metadata(item, settings),
				item["buggy_code"],
				item["main_method_path"],
				item["main_method_signature"],
				item["test_methods"][0],
				None,
				code_runner_config,
			)
			future_to_item[future] = item

		completed = 0

		with tqdm(total=len(items_to_process), desc="Processing") as pbar:
			for future in concurrent.futures.as_completed(future_to_item):
				item = future_to_item[future]
				bug_id = f"{item['defects4j_project']}-{item['defects4j_bug_num']}"

				try:
					result = future.result()
				except Exception as e:
					result = {
						"metadata": item_metadata(item, settings),
						"final_data": error_details(e),
					}
				results.append(result)
				completed += 1
				status = "❌" if "error" in result["final_data"] else "✅"
				pbar.set_postfix_str(f"{status} {bug_id}")
				pbar.update(1)
				if completed % save_interval == 0:
					save_checkpoint(output_path, results)
					print(f"\n💾 Checkpoint saved: {len(results)} total items")

	save_checkpoint(output_path, results)

	print(f"\n{'=' * 60}")
	print("Direct generation finished")
	print(f"{'=' * 60}")
	print(f"Total items: {len(results)}")
	print(
		f"Successfully processed: {sum(1 for r in results if 'error' not in r.get('final_data', {}))}"
	)
	print(f"Failed: {sum(1 for r in results if 'error' in r.get('final_data', {}))}")
	print(f"Results saved to: {output_path}")
	print(f"{'=' * 60}\n")


def _build_parser():
	parser = argparse.ArgumentParser(description="ReLog direct debugging")
	parser.add_argument("--data-path", default="datasets/direct_debugging.json")
	parser.add_argument(
		"--output-path",
		default="results/direct_debugging_results.json",
	)
	parser.add_argument("--max-workers", type=int, default=2)
	parser.add_argument("--save-interval", type=int, default=5)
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
		save_interval=args.save_interval,
		model_name=args.model_name,
		compilation_fix_model_name=args.compilation_fix_model_name,
		temperature=args.temperature,
		cache=args.cache,
		max_compile_fix_attempts=args.max_compile_fix_attempts,
		max_refine_iterations=args.max_refine_iterations,
		code_runner_config=runner_config,
	)
