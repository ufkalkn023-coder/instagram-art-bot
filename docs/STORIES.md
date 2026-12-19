# Instagram Stories on request

`scripts/story.py` turns one publish-ready library work into a 1080x1920 Story and posts it after
the owner approves the image. There is no schedule and nothing is posted on its own.

| Command | What it does | Leaves this Mac |
|---|---|---|
| `find <words>` | Searches title and artist, accents ignored | No |
| `render <work id>` | Writes `output/stories/<work id>.jpg` and prints its `confirm` code | No, except a museum image download when the work is not cached |
| `publish <work id> --confirm <code>` | Posts that exact image once | Yes |
| `status` | Settles attempts with an unknown outcome, lists the live Stories | Reads only |

Rules:

- **Design (owner decision 2026-12-19):** the whole work on a flat ground taken from its own
  colour. Never cropped, never enlarged. The ground is lighter when the work has dark edges. The
  label starts at the work's left edge; the top 250 px and bottom 340 px stay free of text.
- **Approval:** show the owner the draft and wait for a yes in the conversation for that image.
  The code comes from the file's hash, so a changed draft needs a new approval.
- **Apart from the Feed:** files are staged under `stories/`, never under `images/publications/`,
  where an unknown object makes the Feed stop. The publication history is neither read nor
  written, so a Story does not use up a work for the Feed.
- **One attempt:** every attempt is recorded in `data/stories/ledger.jsonl` (local, not in git)
  before the publish call. An unknown outcome blocks that work until `status` settles it. A work
  that was already a Story needs `--again`.

Meta's limits: no music, link, poll or location stickers through the API; post from the phone when
a Story needs one. Credentials come from the Keychain `collector` profile.
