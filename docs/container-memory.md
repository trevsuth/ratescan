# Container memory investigation

## Baseline

The local Mac has 24 GiB of RAM. Docker Desktop was set to 16 GB and
reported about 15.6 GiB available to its VM. In the Grand Island Power-only
comparison on December 6, 2026, Qwen 2.5 7B completed with **21/33 exact
charge matches**, **7/8 charge-period matches**, and zero extraction errors.
Keep that saved run as the quality baseline. Its benchmark ID is
`b46e9154f569477dae52845fb9c1b01e`.

Mistral NeMo 12B returned HTTP 500 on all ten requests. Ollama reported an
8.1 GiB CPU runner with an 8,192-token context and logged repeated kills.
Free VM memory was about 8.8–9.6 GiB during the attempts, swap was nearly
exhausted on retries, and the container's cumulative out-of-memory kill
counter rose from 45 to 55. Qwen 2.5 14B also failed while loading and was
removed. Model-load failures provide no accuracy evidence.

## Pick up here

1. **Measure the baseline by phase.** Record idle memory, a cold Docling
   parse, inference for each of the two passes, and the switch between
   models. Sample both the API and Ollama during the run to catch peaks.
   Record the difference in `oom_kill` before and after each test. Document
   whether the parser is cold and which model is resident.
2. **Test a smaller extraction context.** RateScan currently requests an
   8,192-token context with up to 2,400 output tokens. Try 4,096 on the
   same single-schedule Power-only excerpt, keeping the model and output
   budget fixed. Record truncation or output-limit failures alongside peak
   memory, exact charge matches, period matches, and runtime. Check both a
   short schedule such as 010 and a dense schedule such as 100 before
   changing the default. The judge requests a separate 12,288-token context.
3. **Measure model residency at transitions.** Compare the current behavior
   with explicitly unloading the previous model at model boundaries. Keep
   each model warm through its base-rate and add-on passes to avoid loading
   it twice per excerpt. Retest a single Mistral scan only after measuring
   the available headroom.
4. **Measure Docling's retained memory and repeated work.** The API caches
   the Docling converter and currently parses the PDF once per model in a
   comparison. Measure the API before and after a cold parse and after the
   first inference request. Evaluate sharing one parsed result across all
   models in a comparison. If retained parser memory is material, compare
   releasing the converter with moving parsing to a short-lived worker.
   Track both memory saved and the added startup time.

Run these diagnostics while a scan is active:

```sh
docker stats ratescan-api ratescan-ollama ratescan-mongo
docker compose logs -f api ollama
docker compose exec -T ollama cat /sys/fs/cgroup/memory.events
```

Change one variable per run. A useful improvement reduces peak memory or
eliminates runner kills while preserving charge and period accuracy on the
same inputs. [Parsing workflow](pdf-parsing.md)
