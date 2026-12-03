# Evidence for reviewers

`logs/` is git-ignored because run logs contain retrieved third-party text (PR and issue titles, author usernames). To publish specific runs as evidence:

1. Open the run in the Run Explorer and check it for anything sensitive. Credentials are redacted automatically, but review it anyway.
2. Copy the reviewed file: `cp logs/phase1/<run_id>.jsonl evidence/phase1/`.
3. Cite it in documents as `<run_id> #<sequence>`.

Only real runs belong here. Never edit or fabricate log lines.
