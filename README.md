# Polytopia replay links

Links to replays of tournament games of The Battle of Polytopia played on
[Challengermode](https://www.challengermode.com), updated every Monday and Thursday. Useful for
training bots and studying games.

Each update reads the recent games of Challengermode's top 100 Polytopia players, every tournament of
the most active spaces, and then the other recent games of everyone who played in those.

**Replays expire after about six months.** The game then no longer opens them, so save the ones you
need.

- `data/games.csv`: one row per game.
- `data/expired.csv`: older links, from November 2022 to June 2026, that no longer open.
- `data/no-replay.txt`: Challengermode games without a replay, kept so they are not read again.
- `data/tournaments.csv`: the tournaments read since November 2026, and how completely.

## Columns of `games.csv`

| Column | Meaning |
| --- | --- |
| `game_id`, `url` | The replay. The link opens it in the game. |
| `created_at` | When the game was made (UTC). It is read from the game ID. |
| `mode`, `map_size`, `teams`, `turns` | As Challengermode reports them. `map_size` is the side length: 11 is Tiny. |
| `top_players`, `best_rank` | How many of the game's players were in Challengermode's top 100 when the game was added here, and the best place among them. |
| `elo_high`, `elo_low` | The best and worst Challengermode rating among the players, as it stood in the week of the game. New players start at 1500. Empty if a player had no rating yet, and for games from before November 2026. For strong play on both sides, filter on `elo_low`. |
| `space`, `tournament_id`, `tournament` | Who ran it, and in which tournament. |
| `source` | The Challengermode page with the link. |

Most games from before 2 November 2026 come from an earlier collection and have only the ID, link,
date, space and source.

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
