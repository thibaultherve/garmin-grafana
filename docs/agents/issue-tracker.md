# Issue tracker: GitHub, in Skopia's repository

This fork has no issues of its own: its tickets live in **`thibaultherve/skopia`**, labelled
**`fetcher`**, next to the app that reads what the fetcher writes. Use the `gh` CLI with
`--repo thibaultherve/skopia` from here, since `gh` would otherwise pick this fork.

- **List**: `gh issue list --repo thibaultherve/skopia --label fetcher --state open`
- **Read**: `gh issue view <number> --repo thibaultherve/skopia --comments`
- **Create**: `gh issue create --repo thibaultherve/skopia --label fetcher --title "..." --body "..."`
- **Comment / close**: `gh issue comment` / `gh issue close`, with the same `--repo`.

Write in English. The spec of the clean restart is issue #42; its tickets are #43 to #54.

No pull request is ever proposed upstream from this fork.
