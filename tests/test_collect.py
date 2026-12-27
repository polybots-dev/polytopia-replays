import base64
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import collect as c
import pytest

GAME = "ee699aa2-be7d-4873-ddb2-08df382837b1"


def test_created_at_from_id():
    # Challengermode shows this game starting at 15:00:11 UTC that day.
    assert c.created_at(GAME) == "2026-11-01T14:55:49Z"


def test_link_id():
    assert c.link_id(f"https://share.polytopia.io/g/{GAME.upper()}") == GAME
    for bad in (None, "", "https://share.polytopia.io/g/x", f"https://example.com/g/{GAME}"):
        assert not c.link_id(bad)


def test_missing_matches():
    def m(n, wins, *slots):
        return {"Ordinal": n, "Challenge2Ids": list(slots), "Teams": [{"Score": wins}, {"Score": 0}]}
    seen = {"x": {"WinnerTeamId": "a"}}
    assert c.missing_matches([m(1, 1), m(2, 1, "x")], seen) == 0    # match 1 is a walkover
    assert c.missing_matches([m(1, 1), m(3, 1, "x")], seen) == 1    # match 2 never seen
    assert c.missing_matches([m(1, 2, "x", "y")], seen) == 1        # a decided game not loaded
    assert c.missing_matches([m(1, 1, "old", "x")], seen) == 0      # an expired lobby


G1 = {"Id": "g1".rjust(36, "0"), "Name": "Cup - Match 4 Game 2", "TournamentId": "t1",
      "StartTime": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")}


class FakeSite:
    """Two tournaments: one finished long ago, one missing a match."""
    def __init__(self, missing=0, link=f"https://share.polytopia.io/g/{GAME}"):
        self.missing, self.link, self.opened = missing, link, []
        self.ratings, self.others = {}, {}
        self.profiles, self.users, self.turns = {}, {"x"}, "15"

    def tournaments(self, space, state, since):
        return {} if state == "ongoing" else {"t1": {}}

    def games(self, space, key):
        self.opened.append(key)
        return {"Id": key, "Name": " Cup ", "State": 7, "StartTime": "2026-11-01T15:00:06.5",
                "EndTime": "2026-11-01T15:57:05.8"}, {G1["Id"]: G1}, self.missing

    def ranking(self):
        return {"u1": 3, "u2": 8}

    def history(self, user):
        return self.ratings.get(user, []), self.others.pop(user, {})

    def recent_games(self, user):
        return self.profiles.get(user, {G1["Id"]: G1} if self.missing is None else {})

    def results(self, cid):
        self.opened.append(cid)
        return {"ReplayLink": self.link, "GameMode": "Might", "MapSize": "11",
                "NumberOfTeams": "2", "CurrentTurnNumber": self.turns}, self.users, f"{c.SITE}/s/S/games/{cid}"


NO_GAMES = ["Top player 3: no games loaded", "Top player 8: no games loaded"]


def go(site, data):
    data.mkdir(exist_ok=True)
    return c.run(site, data, ["S"], "2026-10-01", float("inf"), log=lambda s: None)


def test_run_saves_and_does_not_repeat(tmp_path):
    site = FakeSite()
    assert go(site, tmp_path) == (1, NO_GAMES)
    first = (tmp_path / "games.csv").read_text()
    row = c.read(tmp_path / "games.csv", "game_id")[GAME]
    assert row["mode"] == "Might" and row["tournament"] == "Cup"
    assert go(site, tmp_path) == (0, NO_GAMES)
    assert site.opened == ["t1", G1["Id"]]  # a complete tournament is not opened again
    assert (tmp_path / "games.csv").read_text() == first


def test_partial_tournament_is_read_again(tmp_path):
    site = FakeSite(missing=2)
    added, problems = go(site, tmp_path)
    assert added == 1 and len(problems) == 3
    site.missing = 0
    assert go(site, tmp_path) == (0, NO_GAMES)
    assert site.opened == ["t1", G1["Id"], "t1"]  # the known game is not opened again
    assert c.read(tmp_path / "tournaments.csv", "tournament_id")["t1"]["status"] == "complete"


def test_game_without_link_is_not_listed_or_opened_again(tmp_path):
    old = {**G1, "StopTime": "2026-11-01T15:27:06"}
    site = FakeSite(link="")
    site.profiles = {"u1": {G1["Id"]: old}, "u2": {G1["Id"]: old}}
    assert go(site, tmp_path) == (0, [])
    assert go(site, tmp_path) == (0, [])
    assert site.opened == [G1["Id"], "t1"]
    assert c.read(tmp_path / "games.csv", "game_id") == {}


def test_no_tournaments_anywhere_is_an_error(tmp_path):
    site = FakeSite()
    site.tournaments = lambda *a: {}
    with pytest.raises(RuntimeError):
        go(site, tmp_path)


class Response:
    ok, status = True, 200

    def __init__(self, urn, body):
        self.url = "https://x/arena/objects/" + base64.b64encode(urn.encode()).decode().rstrip("=")
        self.body = body

    def json(self):
        return self.body


def test_browser_keeps_objects_by_kind_and_notices_refusal():
    class Page:
        route = on = lambda *a: None
    b = c.Browser(Page(), 0)
    b._keep(Response("cm:challenge:g1", {"Id": "g1"}))
    b._keep(Response("cm:user:u1", {"Name": "someone"}))
    assert b.objects["challenge"] == {"g1": {"Id": "g1"}}
    assert "someone" not in str(b.objects)
    refused = Response("cm:challenge:g2", {})
    refused.status = 429
    b._keep(refused)
    with pytest.raises(c.Refused):
        b.wait(lambda: True, 1)


def test_top_players_games_are_read_first_and_marked(tmp_path):
    site = FakeSite()
    site.users = {"u1", "u2", "x"}
    site.profiles = {"u1": {G1["Id"]: G1}, "u2": {G1["Id"]: G1}}
    assert go(site, tmp_path) == (1, [])
    row = c.read(tmp_path / "games.csv", "game_id")[GAME]
    assert (row["top_players"], row["best_rank"]) == ("2", "3")
    assert (row["space"], row["tournament"], row["tournament_id"]) == ("S", "Cup", "t1")
    assert site.opened == [G1["Id"], "t1"]  # once, though two profiles and a tournament have it


def test_a_full_profile_of_unknown_games_is_reported(tmp_path):
    site = FakeSite()
    site.profiles = {"u1": {G1["Id"]: G1}, "u2": {G1["Id"]: G1}}
    go(site, tmp_path)
    new = {str(n).rjust(36, "0"): {**G1, "Id": str(n).rjust(36, "0")} for n in range(25)}
    site.profiles["u2"] = new
    assert "may have played more" in go(site, tmp_path)[1][0]


def test_a_game_of_no_turns_is_not_listed(tmp_path):
    site = FakeSite()
    site.turns = "0"
    go(site, tmp_path)
    assert c.read(tmp_path / "games.csv", "game_id") == {}


def test_slow_pages_are_skipped_until_three_in_a_row(tmp_path):
    class Page:
        route = on = lambda *a: None
        tries = 0

        def goto(self, *a, **k):
            self.tries += 1
            raise Exception("Page.goto: Timeout 45000ms exceeded.")
    b = c.Browser(Page(), 0)
    assert b.results("g") is None and b.results("g") is None
    assert b.page.tries == 4
    with pytest.raises(c.Refused):
        b.results("g")


def test_a_tournament_that_does_not_open_does_not_end_the_run(tmp_path):
    site = FakeSite()

    def slow(space, key):
        raise c.SlowPage(key)
    site.games = slow
    added, problems = go(site, tmp_path)
    assert added == 0 and any("did not open" in p for p in problems)


def test_rating_at_is_the_last_one_before_the_game():
    h = [{"X": "2026-12-09T00:00:00", "Y": 1600.4}, {"X": "2026-12-16T00:00:00", "Y": 1650}]
    assert c.rating_at(h, "2026-12-10T10:00:00.5") == 1600
    assert c.rating_at(h, "2026-12-20T10:00:00") == 1650
    assert c.rating_at(h, "2026-12-01T10:00:00") is None
    assert c.rating_at([], "2026-12-01T10:00:00") is None


def test_ratings_are_saved_only_when_known_for_every_player(tmp_path):
    long_ago = [{"X": "2026-01-01T00:00:00", "Y": 1700}]
    site = FakeSite()
    site.users, site.ratings = {"a", "b"}, {"a": long_ago, "b": [{**long_ago[0], "Y": 1550}]}
    go(site, tmp_path / "1")
    row = c.read(tmp_path / "1/games.csv", "game_id")[GAME]
    assert (row["elo_high"], row["elo_low"]) == ("1700", "1550")
    del site.ratings["b"]
    go(site, tmp_path / "2")
    row = c.read(tmp_path / "2/games.csv", "game_id")[GAME]
    assert (row["elo_high"], row["elo_low"]) == ("", "")


def test_other_recent_games_of_the_players_are_read_too(tmp_path):
    other = "g2".rjust(36, "0")
    site = FakeSite()
    site.others = {"x": {other: {**G1, "Id": other}, "old": {**G1, "Id": "old", "StartTime": "2020"}}}
    go(site, tmp_path)
    assert site.opened == ["t1", G1["Id"], other]


def test_browser_reads_the_rating_history():
    class Page:
        route = on = lambda *a: None
    b = c.Browser(Page(), 0)
    r = Response("cm:x:y", {"Name": "ELO", "Entries": [{"X": "2026-12-02T00:00:00", "Y": 1996}]})
    r.url = "https://x/api/Insight/ratings/elo_history?userId=u1&gameBrand=87"
    b._keep(r)
    assert b.history("u1") == ([{"X": "2026-12-02T00:00:00", "Y": 1996}], {})
