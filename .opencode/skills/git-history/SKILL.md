---
name: git-history
description: Keep Git history clean when committing or pushing changes.
---

# Git history

Before each commit and push, run:

```bash
python3 scripts/check_git_history.py --repo <dir> --head <branch>
```

Fix every reported violation until the command exits with status 0. Amend the
commit that needs correction instead of adding a follow-up commit.
