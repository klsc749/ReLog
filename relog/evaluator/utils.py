import hashlib
import json
from pathlib import Path

from ..pipeline import check_direct_target, check_target, error_details, item_metadata


def case_key(item):
	return item["jira_id"], item["commit_hash"]


def evaluation_inputs(input_path, ground_truth_path, *, indirect):
	rows = json.loads(Path(input_path).read_bytes())
	raw = Path(ground_truth_path).read_bytes()
	dataset = json.loads(raw)
	truth = {case_key(item): item for item in dataset}
	if not rows or len(rows) != len(dataset) or len(truth) != len(dataset):
		raise ValueError("Evaluation requires one result per reference case, including failures")
	settings = rows[0]["metadata"]["generation"]
	if settings["dataset_sha256"] != hashlib.sha256(raw).hexdigest():
		raise ValueError("Ground truth differs from the generation dataset")
	seen = set()
	for row in rows:
		meta = row["metadata"]
		key = case_key(meta)
		if key not in truth or key in seen:
			raise ValueError(f"Unknown or duplicate case: {key}")
		seen.add(key)
		item = truth[key]
		expected = item_metadata(item, settings)
		if any(meta[k] != value for k, value in expected.items()):
			raise ValueError(f"Mixed generation settings or case mismatch: {key}")
		if indirect:
			for i, (result, caller) in enumerate(
				zip(row["caller_methods_results"], item["caller_methods"], strict=True)
			):
				if (
					result["caller_method_index"] != i
					or result["method_signature"] != caller["signature"]
				):
					raise ValueError(f"Caller mismatch: {key}, {i}")
				check_target(
					result["result"],
					expected,
					caller["code"],
					caller["file_path"],
					caller["signature"],
					item["trigger_test_methods"][0],
				)
		else:
			check_direct_target(row, item, settings)
	if indirect:
		truth = {k: v["buggy_method"] for k, v in truth.items()}
	return rows, truth, settings


def localization_metrics(total, detected, correct, unverified):
	return {
		"samples": total,
		"detected": detected,
		"verified_true_positives": correct,
		"unverified": unverified,
		"precision": correct / detected if detected and not unverified else None,
		"recall": correct / total if total and not unverified else None,
		"f1": 2 * correct / (total + detected) if total and not unverified else None,
	}


def evaluate_stage(errors, stage, operation, **inputs):
	try:
		return operation(**inputs)
	except Exception as exc:
		errors[stage] = error_details(exc)
		print(f"{stage} failed: {exc}")
		return None


def evaluation_paths(args):
	base = Path(args.input_path).with_suffix("")
	return (
		args.result_path or f"{base}_evaluation.json",
		args.statistics_path or f"{base}_statistics.json",
	)
