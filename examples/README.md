# Sub0 Runnable Examples (Windows PowerShell)

All examples use `.\.venv\Scripts\sub0.exe` under strict `$0.00` guardrails.

## 1. Validate Agent Tree (Zero API Keys, Zero Network)
```powershell
.\.venv\Scripts\sub0.exe --dry-run
```

## 2. Code Review (`--task code-review`)
```powershell
.\.venv\Scripts\sub0.exe --file examples/sample_buggy.py --task code-review
```

## 3. CSV Comparison (`--task csv-compare`)
```powershell
.\.venv\Scripts\sub0.exe --file examples/sample_comparison.csv --task csv-compare
```

## 4. General Prompt (`--task general`)
```powershell
.\.venv\Scripts\sub0.exe --task general "Summarize the benefits of fail-closed $0.00 AI guardrails in 3 bullets."
```

## 5. View Local Run Telemetry Summary
```powershell
.\.venv\Scripts\sub0.exe --stats
```
