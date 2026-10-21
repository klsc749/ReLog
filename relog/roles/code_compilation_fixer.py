import json

import dspy

from ..base_dspy import BaseDspy
from ..utils import LogInstructionApplier


class DirectCompilationErrorFixerSign(dspy.Signature):
	numbered_code: str = dspy.InputField(desc="The original code with line numbers for reference.")
	applied_instructions: str = dspy.InputField(
		desc="JSON array of logging instructions that were applied to the code."
	)
	compilation_error_info: str = dspy.InputField(desc="Compilation error message from javac.")
	previous_fix_history: str = dspy.InputField(
		desc="History of previous fix attempts in this round (empty if first attempt)."
	)

	error_analysis: str = dspy.OutputField(
		desc=(
			"Analyze the compilation error step by step:\n"
			"0. HISTORY CHECK: Review previous_fix_history. If the same error persists, "
			"identify what went wrong in the previous fix.\n"
			"1. ROOT CAUSE: Identify which log instruction(s) caused the error.\n"
			"2. ERROR TYPE: Classify (e.g., syntax error, undefined variable, unreachable code).\n"
			"3. IMPACT: Determine if other logs are affected.\n"
			"4. FIX STRATEGY: Describe the specific changes needed.\n"
		)
	)

	fixed_instructions: str = dspy.OutputField(
		desc=(
			"Generate the COMPLETE fixed instruction list as a JSON array.\n\n"
			"📋 INSTRUCTIONS:\n"
			"1. Start with ALL instructions from applied_instructions\n"
			"2. Fix ONLY the problematic ones that caused the compilation error\n"
			"3. Keep all other instructions unchanged\n"
			"4. Return the complete updated list\n\n"
			"📋 EACH INSTRUCTION MUST HAVE:\n"
			"- line_number: <int> - Where to insert the log\n"
			'- position: "before" or "after" - Position relative to the line\n'
			"- log_statement: <string> - Complete Java print statement\n\n"
			"⚠️ DO NOT INCLUDE:\n"
			"- reason field (not needed)\n"
			"- priority field (not needed)\n"
			"- Any other extra fields\n\n"
			"⚠️ CRITICAL FIX RULES:\n"
			"1. MULTI-LINE STATEMENTS:\n"
			"   - If a log is inserted in the middle of if/while/for/return statements, move it\n"
			"   - Place it INSIDE the code block (after '{') or BEFORE the statement starts\n"
			"2. VARIABLE SCOPE:\n"
			"   - If a log references an undefined variable, move it after the variable declaration\n"
			"   - Check that all variables in log_statement are in scope at the insertion point\n"
			"3. SYNTAX ERRORS:\n"
			"   - Fix escape sequences (use '\\\\n' for newline in Java strings)\n"
			"   - Ensure log_statement ends with semicolon\n"
			"   - Check parentheses and quotes are balanced\n"
			"4. PRESERVATION:\n"
			"   - Only modify instructions that are causing errors\n"
			"   - Keep the same number of instructions (unless removing duplicates)\n"
			"   - Maintain the original intent of each log\n\n"
			"📤 OUTPUT FORMAT:\n"
			"Return ONLY a valid JSON array with this exact structure:\n"
			"[\n"
			"  {\n"
			'    "line_number": 2,\n'
			'    "position": "after",\n'
			'    "log_statement": "System.out.println(\\"DEBUG: x=\\" + x);"\n'
			"  },\n"
			"  {\n"
			'    "line_number": 5,\n'
			'    "position": "before",\n'
			'    "log_statement": "System.out.println(\\"DEBUG: Entering loop\\");"\n'
			"  }\n"
			"]\n\n"
			"⚠️ IMPORTANT:\n"
			"- Do NOT wrap the JSON in markdown code blocks\n"
			"- Do NOT add explanations outside the JSON\n"
			"- Return the complete instruction list (not just the changed ones)"
		)
	)


class DirectCompilationFixer(BaseDspy):
	def _post_init(self, **kwargs):
		self.fixer_signature = DirectCompilationErrorFixerSign
		self.applier = LogInstructionApplier()
		self.compilation_fix_history_records = []

	def fix_compilation_error(
		self, original_code_snippet, applied_instructions, compilation_error_info, max_llm_retries=3
	):
		numbered_code = self.applier.add_line_numbers(original_code_snippet)

		instructions_str = self._format_instructions_for_llm(applied_instructions)

		history_summary = self._build_compilation_history(self.compilation_fix_history_records)

		with self.use_model():
			fixer = dspy.ChainOfThought(self.fixer_signature)

			for attempt in range(max_llm_retries):
				try:
					result = fixer(
						numbered_code=numbered_code,
						applied_instructions=instructions_str,
						compilation_error_info=compilation_error_info,
						previous_fix_history=history_summary,
					)

					fixed_instructions = self.applier.parse_instructions(result.fixed_instructions)

					if not fixed_instructions:
						raise ValueError("Compilation repair produced no logging instructions")
					fixed_code, apply_report = self.applier.apply_instructions(
						original_code_snippet, fixed_instructions
					)

					self.compilation_fix_history_records.append(
						{
							"round": len(self.compilation_fix_history_records) + 1,
							"original_error": compilation_error_info,
							"error_analysis": result.error_analysis,
							"instructions_before": applied_instructions,
							"instructions_after": fixed_instructions,
						}
					)

					return fixed_code, fixed_instructions, result.error_analysis, apply_report

				except Exception as e:
					print(
						f"❌ Direct compilation fix attempt {attempt + 1}/{max_llm_retries} failed: {e}"
					)
					if attempt == max_llm_retries - 1:
						raise RuntimeError(
							f"Compilation repair failed after {max_llm_retries} attempts"
						) from e

		raise RuntimeError("Max LLM retries exceeded for direct compilation fixing.")

	def _format_instructions_for_llm(self, instructions):
		return json.dumps(instructions, indent=2)

	def _build_compilation_history(self, history_records):
		if not history_records:
			return "No previous compilation fixes attempted."

		lines = [f"Previous compilation fix attempts: {len(history_records)}"]

		for record in history_records[-3:]:
			lines.append(f"\nRound {record['round']}:")

			error_snippet = record["original_error"][:150]
			if len(record["original_error"]) > 150:
				error_snippet += "..."
			lines.append(f"  Error: {error_snippet}")

			before = record.get("instructions_before", [])
			after = record.get("instructions_after", [])

			lines.append(f"  Instructions: {len(before)} → {len(after)}")

			if before and after:
				changed_lines = set(i["line_number"] for i in before) ^ set(
					i["line_number"] for i in after
				)
				if changed_lines:
					lines.append(f"  Changed lines: {sorted(changed_lines)}")

			if record.get("error_analysis"):
				analysis_snippet = record["error_analysis"][:150]
				if len(record["error_analysis"]) > 150:
					analysis_snippet += "..."
				lines.append(f"  Analysis: {analysis_snippet}")

		lines.append(
			"\n⚠️  LEARN from failures: If the same error persists, try a DIFFERENT approach!"
		)

		return "\n".join(lines)
