# Defects4J runner

Follow the [setup instructions](../README.md#setup). The build installs Java 11 and downloads the Defects4J projects and [Mockito dependencies](gradle-deps.sha256).

`make -C executor smoke` runs [Cli-3](scripts/smoke_test.py) and checks the injected log and expected assertion failure. Inspect `executor/.cache/smoke/out/output.json` for the logs and stack trace.

## Run a job

```bash
bash executor/scripts/run_job.sh --dataset datasets \
  --input executor/.cache/smoke/out/input.json --out .cache/jobs/cli
```

The runner reads the method and first test from `/dataset/direct_debugging.json` inside the container. ReLog passes `method_path`, `method_signature` and `test_method` explicitly with `--no-dataset`.

| `output.json` status | Meaning |
| --- | --- |
| `success` | Defects4J returned a test report. A failure trace maps to `runtime_error` in ReLog. |
| `compile_failed` | Java compilation failed. |
| `test_timeout` | The test reached `D4J_TEST_TIMEOUT_SECONDS` (default 300). |
| `fatal_error` | Setup, execution or report validation failed, or capture exceeded `D4J_MAX_LOG_LINES` (default 100). |
