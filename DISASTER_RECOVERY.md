# Sub0 Disaster Recovery (5 Commands)

Wave 0 ID: **0320**.

Run from PowerShell after a clean checkout or disk restore:

```powershell
# 1. Restore repo & inspect latest clean commit
git status; git log -n 3 --oneline

# 2. Rebuild isolated Python environment from pyproject.toml
uv sync --extra dev

# 3. Verify Windows Credential Manager / env secrets exist (never prints values)
.\.venv\Scripts\python.exe -c "from sub0.credman import get_sub0_secret; print(get_sub0_secret('QWEN4_API_KEY')[1])"

# 4. Run full unit & Wave 0 security verification suite
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider

# 5. Confirm zero-cost routing health and CLI stats
.\.venv\Scripts\python.exe -m sub0.cli --stats
```
