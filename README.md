# Polytopia replay links

Links to replays of tournament games of The Battle of Polytopia played on
[Challengermode](https://www.challengermode.com), updated every Monday. Useful for training bots and
studying games.

- `data/games.csv`: one row per game.
- `data/tournaments.csv`: the tournaments read since November 2026, and how completely.

## Columns of `games.csv`

| Column | Meaning |
| --- | --- |
| `game_id`, `url` | The replay. The link opens it in the game. |
| `created_at` | When the game was made (UTC). It is read from the game ID. |
| `mode`, `map_size`, `teams`, `turns` | As Challengermode reports them. `map_size` is the side length: 11 is Tiny. |
| `space`, `tournament_id`, `tournament` | Who ran it, and in which tournament. |
| `source` | The Challengermode page with the link. |

Games from before 2 November 2026 come from an earlier collection and have only the ID, link, date,
space and source.

**Old replays may not open.** In early November 2026, most games from after 7 May 2026 opened and
almost none from before it did. Save the replays you need.

There are no player names here. Games without a replay link, such as no-shows, are left out.

## Run it yourself

```sh
pip install -r requirements.txt
playwright install chromium
python collect.py --days 14
```

It opens public pages one at a time in a headless browser, without an account, and stops if the site
refuses it. A tournament that could not be read completely is marked `partial` and read again on the
next run. Tests: `pip install pytest && python -m pytest tests`.

To add a Challengermode space, add its name to `SPACES` in `collect.py`.

Not affiliated with Midjiwan or Challengermode. The code is under the Apache License 2.0.
