# ReLog

[ASE 2026 paper](https://doi.org/10.1145/3832783.3837463) · [Citation](CITATION.cff) · [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

ReLog adds logging statements to Java methods, runs the first test listed for each defect and refines the logs using execution feedback.

| Dataset | Defects | Instrumented methods | Task |
| --- | ---: | --- | --- |
| [Direct](datasets/direct_debugging.json) | 311 | 311 target methods | Localization and repair |
| [Indirect](datasets/indirect_debugging.json) | 225 | 256 callers, including 85 from test sources | Localization from caller code and logs |

## Setup

Use Linux x86-64, Python 3.12, uv, Podman and GNU Make. Run from the project root.

```bash
uv sync --locked
uv run --locked python -m unittest discover -s tests
make -C executor build
make -C executor smoke
cp relog/config/llm_config.json relog/config/llm_config.local.json
export RELOG_LLM_CONFIG_PATH="$PWD/relog/config/llm_config.local.json"
```

Set the API key in the local copy. The default alias `deepseek-v3` requests `deepseek-chat`. Both workflows allow five refinement rounds and five compilation repair attempts per version.

## Run a workflow

Both workflows process a full dataset and call model APIs. Direct generation resumes from checkpoints and retries failed cases. Indirect generation saves at completion. For a new experiment, use a fresh generation `--output-path` as the evaluator’s `--input-path`.

### Direct

```bash
uv run --locked python -m relog.direct
uv run --locked python -m relog.evaluator.direct \
  --input-path results/direct_debugging_results.json \
  --ground-truth-path datasets/direct_debugging.json
```

### Indirect

```bash
uv run --locked python -m relog.indirect
uv run --locked python -m relog.evaluator.indirect \
  --input-path results/indirect_debugging_results.json \
  --ground-truth-path datasets/indirect_debugging.json
```

## Results

`results/` contains generated code and logs, per-case judgments (`*_evaluation.json`) and automatic scores (`*_statistics.json`). See §4.1.3 of the paper for the manual review procedure.

- `automatic_localization` reports precision, recall and F1 per dataset, counting each defect once. Evaluation includes empty logs and logs collected before a [test timeout](executor/README.md).
- Compilation failures and empty logs (`empty_log_count`) are counted per target in Direct and per caller in Indirect.
- `repair.generated` counts candidate methods. `repair_verification.correct` counts exact matches to `fixed_code` and alternatives the model judges equivalent. The verifier compares methods without executing candidate patches.
