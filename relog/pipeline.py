import hashlib
import json
from pathlib import Path

from .base_dspy import BaseDspy
from .code_runner import CodeRunner
from .roles.code_compilation_fixer import DirectCompilationFixer
from .roles.initial_logger import InitialLogger
from .roles.log_sufficient_evaluator import LogSufficientEvaluator
from .roles.logging_code_refiner import LoggingCodeRefiner
from .utils import LogInstructionApplier

DEFAULT_MODEL = "deepseek-v3"
DEFAULT_ITERATIONS = 5


def load_experiment(
	data_path,
	model_name,
	compilation_fix_model_name,
	temperature,
	cache,
	max_compile_fix_attempts,
	max_refine_iterations,
):
	if max_refine_iterations < 0 or max_compile_fix_attempts < 0:
		raise ValueError("Refinement and compilation repair counts must be nonnegative")
	raw = Path(data_path).read_bytes()
	dataset = json.loads(raw)
	keys = {(x["defects4j_project"], x["defects4j_bug_num"]) for x in dataset}
	if len(keys) != len(dataset):
		raise ValueError("Duplicate Defects4J project and bug number")
	fixer = model_name if compilation_fix_model_name is None else compilation_fix_model_name
	routes = json.loads(BaseDspy.config_file().read_text(encoding="utf-8"))
	settings = {
		"dataset_sha256": hashlib.sha256(raw).hexdigest(),
		"model_name": model_name,
		"compilation_fix_model_name": fixer,
		"models": {
			name: BaseDspy.model_settings(routes[name], temperature) for name in (model_name, fixer)
		},
		"temperature": temperature,
		"cache": cache,
		"max_compile_fix_attempts": max_compile_fix_attempts,
		"max_refine_iterations": max_refine_iterations,
	}
	return dataset, settings


def item_metadata(item, settings):
	return {
		"jira_id": item["jira_id"],
		"commit_hash": item["commit_hash"],
		"defect4j_bug_num": item["defects4j_bug_num"],
		"defect4j_project": item["defects4j_project"],
		"generation": settings,
	}


def check_target(row, expected, source, path, signature, test):
	if "error" in row["final_data"]:
		return
	target = dict(
		**expected,
		code_snippet=source,
		method_path=path,
		method_signature=signature,
		test_method=test,
	)
	if any(row["metadata"][key] != value for key, value in target.items()):
		raise ValueError(f"Generation target or settings mismatch: {expected['jira_id']}")


def check_direct_target(row, item, settings):
	check_target(
		row,
		item_metadata(item, settings),
		item["buggy_code"],
		item["main_method_path"],
		item["main_method_signature"],
		item["test_methods"][0],
	)


def error_details(exc):
	return {
		"error": str(exc),
		"error_type": type(exc).__name__,
		"cause_chain": f"{type(exc.__cause__).__name__}: {exc.__cause__}"
		if exc.__cause__
		else None,
	}


def instrument(
	metadata, code, method_path, method_signature, test_method, caller_index, code_runner_config
):
	if code_runner_config:
		CodeRunner.configure_paths(**code_runner_config)
	settings = metadata["generation"]
	model = {k: settings[k] for k in ("model_name", "temperature", "cache")}
	target = {
		"method_path": method_path,
		"method_signature": method_signature,
		"test_method": test_method,
	}
	iterations = []
	final = {}
	result = {
		"metadata": {
			**metadata,
			**target,
			"code_snippet": code,
			"numbered_code_snippet": LogInstructionApplier.add_line_numbers(code),
		},
		"refinement_iterations": iterations,
		"final_data": final,
	}

	def execute(snippet):
		logs, outcome, status = CodeRunner.run_code(
			metadata["defect4j_bug_num"],
			metadata["defect4j_project"],
			snippet,
			target=target,
			caller_index=caller_index,
		)
		return {"runtime_logs": logs, "execution_outcome": outcome, "normalized_status": status}

	try:
		initial = result["initial_data"] = execute(code)
		if initial["normalized_status"] in {"fatal_error", "unknown", "compile_failed"}:
			raise RuntimeError(initial["execution_outcome"])
		instrumented, instructions, report = InitialLogger(**model).add_initial_logging_code(
			code, initial["execution_outcome"]
		)
		initial.update(instrumented_code=instrumented, instructions=instructions, report=report)
		critic = LogSufficientEvaluator(**model)
		refiner = LoggingCodeRefiner(**model)

		for index in range(settings["max_refine_iterations"] + 1):
			execution = execute(instrumented)
			record = {"iteration": index + 1, **execution}
			repairs = []
			if (
				execution["normalized_status"] == "compile_failed"
				and settings["max_compile_fix_attempts"]
			):
				fixer = DirectCompilationFixer(
					**{**model, "model_name": settings["compilation_fix_model_name"]}
				)
				record["compilation_fix_rounds"] = repairs
				final["pending_compilation_fix"] = record
				for attempt in range(settings["max_compile_fix_attempts"]):
					instrumented, instructions, analysis, fix_report = fixer.fix_compilation_error(
						code, instructions, execution["execution_outcome"]
					)
					execution = execute(instrumented)
					repairs.append(
						{
							"attempt": attempt + 1,
							"fixed_code": instrumented,
							"fixed_instructions": instructions,
							"error_analysis": analysis,
							"report": fix_report,
							**execution,
						}
					)
					if execution["normalized_status"] != "compile_failed":
						break

				final.pop("pending_compilation_fix")

			if (
				execution["normalized_status"] in {"fatal_error", "unknown", "compile_failed"}
				or index == settings["max_refine_iterations"]
			):
				final["final_compilation_fix_rounds"] = repairs
				break

			iterations.append(record)
			sufficient, analysis, suggestions, evaluation = critic.evaluate_log_sufficiency(
				code, instructions, execution["runtime_logs"], execution["execution_outcome"]
			)
			record["sufficiency_evaluation"] = {
				"is_sufficient": sufficient,
				"analysis": analysis,
				"suggestions": suggestions,
				"report": evaluation,
			}
			if sufficient:
				record["refinement"] = "Not needed - logs sufficient"
				break
			instructions, refinement, instrumented, applied = refiner.refine_logging_code(
				code, instructions, suggestions
			)
			record["refinement"] = {
				"refinement_instructions": instructions,
				"refinement_report": refinement,
				"apply_report": applied,
				"refined_code": instrumented,
			}

		final.update(
			execution,
			instrumented_code=instrumented,
			instructions=instructions,
			total_iterations=len(iterations),
			evaluation_summary=critic.get_evaluation_summary(),
		)
		if execution["normalized_status"] in {"compile_failed", "fatal_error", "unknown"}:
			raise RuntimeError(execution["execution_outcome"])
	except Exception as exc:
		final.update(error_details(exc))
		print(f"Failed {metadata['defect4j_project']}-{metadata['defect4j_bug_num']}: {exc}")
	return result
