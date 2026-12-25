# Sub0 Offline Backup Checklist

1. Run weekly: `git bundle create sub0.bundle --all` and copy to offline USB drive.
2. Verify bundle integrity: `git bundle verify sub0.bundle`.
3. Never include `.env`, API keys, or bearer tokens in the USB bundle.
4. Keep at least 2 dated weekly bundles before pruning older snapshots.
