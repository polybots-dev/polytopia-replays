"""Collect Polytopia replay links from public Challengermode tournament pages.

One signed-out headless browser opens pages one at a time and reads the data each page loads for
itself. It stops at the first sign of being refused (401, 403, 429) and never logs in. No player
names or profiles are saved.
"""
import argparse, base64, csv, json, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SITE = "https://www.challengermode.com"
SPACES = ["PolyChampions", "TLC", "Duelists", "Polytopia", "dasapiiandragons", "RoninPolychampions"]
POLYTOPIA = 87  # Challengermode's GameBrand
FINISHED = 7    # tournament State
GAME_FIELDS = ["game_id", "url", "created_at", "mode", "map_size", "teams", "turns",
               "top_players", "best_rank", "elo_high", "elo_low", "space", "tournament_id", "tournament", "source"]
TOURNAMENT_FIELDS = ["tournament_id", "space", "tournament", "started_at", "ended_at", "games",
                     "links", "status"]
KINDS = ("tournament_match2", "tournament_challenge2", "challenge", "default_game",
         "default_game_results", "default_competitor", "ranking_list")
KEPT_DAYS = 180  # the game deletes replays after about six months
PROFILE_GAMES = 25  # a profile shows this many recent games
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"


class Refused(Exception):
    pass


class SlowPage(Exception):
    pass


def created_at(game_id):
    """The creation time (UTC) in a game ID: its last 8 bytes start with .NET ticks."""
    a, b = game_id.split("-")[3:]
    ticks = int(b + a, 16) & 0xFFFFFFFFFFFF0000
    when = datetime(1, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def link_id(link):
    m = re.fullmatch(rf"https://share\.polytopia\.io/g/({UUID})/?", (link or "").strip().lower())
    return m and m[1]


def read(path, key):
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {r[key]: r for r in csv.DictReader(f)}


def write(path, rows, fields, order):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields, lineterminator="\n")
        w.writeheader()
        w.writerows(sorted(rows.values(), key=lambda r: tuple(r[k] for k in order)))
    tmp.replace(path)


def missing_matches(matches, slots):
    """How much a tournament's match pages did not show: gaps in the match numbers, and matches
    whose score needs more decided games than we saw. Expired lobbies are listed in a match but
    never loaded, so an unseen lobby alone means nothing."""
    numbers = {m["Ordinal"] for m in matches}
    missing = max(numbers, default=0) - len(numbers)
    for m in matches:
        ids = m.get("Challenge2Ids") or []
        unseen = sum(i not in slots for i in ids)
        decided = sum(bool(slots[i].get("WinnerTeamId")) for i in ids if i in slots)
        wins = sum(int(t.get("Score") or 0) for t in m.get("Teams") or [])
        missing += min(unseen, max(0, wins - decided))
    return missing


def rating_at(history, when):
    """The last rating on or before `when`, from a profile's weekly history."""
    past = [(p["X"], p["Y"]) for p in history if p["X"][:19] <= when[:19]]
    return round(max(past)[1]) if past else None


class Browser:
    """Keeps every object of the KINDS above by ID for the whole run: the site caches what it has
    loaded, so a later page showing the same object does not load it again."""

    def __init__(self, page, delay):
        self.page, self.delay = page, delay
        self.objects, self.found, self.refused = {k: {} for k in KINDS}, {}, None
        self.elo = {}  # user ID to rating history
        self.slow = 0  # pages in a row that did not open
        page.route("**/*", lambda r: r.abort() if r.request.resource_type in
                   ("image", "media", "font") else r.continue_())
        page.on("response", self._keep)

    def _keep(self, response):
        if "/SearchAggregation/" in response.url and response.ok:
            try:
                asked = json.loads(response.request.post_data)["Searches"]
                for q, a in zip(asked, response.json()):
                    if q["Index"] == "tournament":
                        self.found[q["Skip"]] = (q["Take"], a["Results"])
            except Exception:
                pass  # tournaments() notices a missing block
        if "/ratings/elo_history" in response.url and response.ok:
            try:
                user = parse_qs(urlsplit(response.url).query)["userId"][0]
                self.elo[user] = response.json()["Entries"]
            except Exception:
                pass  # history() then has nothing for this player
        if "/arena/objects/" not in response.url:
            return
        if response.status in (401, 403, 429):
            self.refused = response.status
            return
        try:
            urn = base64.b64decode(response.url.rsplit("/", 1)[1] + "==").decode()
            _, kind, key = urn.split(":")
            if kind in self.objects:
                self.objects[kind][key] = response.json()
        except Exception:
            pass  # an aborted or empty response; completeness is checked by the callers

    def open(self, path):
        time.sleep(self.delay)
        self.found = {}
        for attempt in (1, 2):
            try:
                r = self.page.goto(SITE + path, wait_until="domcontentloaded", timeout=45000)
                break
            except Exception as e:
                if "Timeout" not in str(e) and "net::" not in str(e):
                    raise
                time.sleep(10 * self.delay)
        else:
            self.slow += 1
            if self.slow == 3:
                raise Refused("three pages in a row did not open")
            raise SlowPage(path)
        self.slow = 0
        if r is None or r.status in (401, 403, 429):
            raise Refused(f"{r and r.status} on {path}")

    def wait(self, done, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if self.refused:
                raise Refused(f"{self.refused} on a data request")
            if done():
                return True
            self.page.wait_for_timeout(200)
        return False

    def scroll(self):
        self.page.mouse.move(700, 900)
        self.page.mouse.wheel(0, 1200)
        self.page.wait_for_timeout(700)

    def tournaments(self, space, state, since):
        """Polytopia tournaments of a space scheduled after `since`, from the list's own search:
        blocks of results, newest first, that load as the list is scrolled."""
        self.open(f"/s/{space}/tournaments?filter=%7B%22state%22%3A%22{state}%22%7D")
        rows, skip = {}, 0
        while True:
            for _ in range(30):
                if self.wait(lambda: skip in self.found, 1):
                    break
                self.scroll()
            else:
                raise RuntimeError(f"{space}: the {state} tournament list did not load")
            take, block = self.found[skip]
            rows.update({t["Id"]: t for t in block})
            if len(block) < take or all((t["ScheduledStartTime"] or "9") < since for t in block):
                break
            skip += take
        return {i: t for i, t in rows.items()
                if t["GameBrand"] == POLYTOPIA and (t["ScheduledStartTime"] or "") >= since}

    def tournament(self, key):
        """The open tournament page's own record, which is in the page itself."""
        data = self.page.evaluate("window.cmArenaParams.data2")
        for x in json.loads(base64.b64decode(data + "==")):
            if isinstance(x, dict) and x.get("Urn") == f"cm:tournament:{key}":
                return x
        raise RuntimeError(f"No tournament record in the page of {key}")

    def games(self, space, key):
        """(tournament, played games, how much we could not see), over all its stages."""
        slots, games = self.objects["tournament_challenge2"], self.objects["challenge"]
        stage, t, brackets = 1, None, [None]
        matches = lambda: [m for m in self.objects["tournament_match2"].values()
                           if m["BracketId"] in brackets]
        while stage <= len(brackets):
            self.open(f"/s/{space}/tournaments/{key}/matches/{stage}")
            t = self.tournament(key)
            brackets = t["Bracket2Ids"] or []
            rows = lambda: self.page.query_selector("div[data-index]")
            gone = lambda: "stage does not exist" in self.page.inner_text("body")
            self.wait(lambda: rows() or gone(), 15)
            still, before = 0, None
            while rows() and still < 4:
                self.wait(lambda: not missing_matches(matches(), slots), 1)
                now = (len(matches()), self.page.evaluate(
                    "Math.max(...[...document.querySelectorAll('div[data-index]')]"
                    ".map(e => +e.dataset.index))"))
                still = still + 1 if now == before else 0
                before = now
                self.scroll()
            stage += 1
        lobbies = [slots[i] for m in matches() for i in m.get("Challenge2Ids") or [] if i in slots]
        ids = [x["ChallengeId"] for x in lobbies if x.get("ChallengeId")]
        decided = [x["ChallengeId"] for x in lobbies if x.get("WinnerTeamId")]
        self.wait(lambda: all(i in games for i in decided), 5)
        missing = (missing_matches(matches(), slots) + sum(i not in games for i in decided)
                   + len(set(brackets) - {m["BracketId"] for m in matches()}))
        return t, {i: games[i] for i in ids if i in games and games[i].get("StopTime")}, missing

    def results(self, challenge_id):
        """(result fields, players' user IDs, the page's address), or None if it did not load."""
        try:
            self.open(f"/games/{challenge_id}")
        except SlowPage:
            return None
        loaded, players = self.objects["default_game_results"], self.objects["default_competitor"]
        if not self.wait(lambda: challenge_id in loaded, 15):
            return None
        ids = lambda: self.objects["default_game"].get(challenge_id, {}).get("CompetitorIds") or []
        self.wait(lambda: ids() and all(i in players for i in ids()), 5)
        users = {players[i]["UserId"] for i in ids() if i in players}
        fields = {r["FieldName"]: r["DataJson"] for r in loaded[challenge_id].get("Results") or []}
        return fields, users, self.page.url

    def ranking(self):
        """User ID to place, for the site's top 100 Polytopia players."""
        self.open("/polytopia/ranking")
        lists = self.objects["ranking_list"]
        if not self.wait(lambda: lists, 20):
            raise RuntimeError("The ranking did not load")
        return {e["UserId"]: e["Placement"] for x in lists.values() for e in x["Entries"]}

    def recent_games(self, user, seconds=8, first=lambda: True):
        """The games on a player's profile, whichever space or tournament they were in."""
        games = self.objects["challenge"]
        games.clear()
        self.forget()
        self.open(f"/users/{user}/stats?gameBrand={POLYTOPIA}")
        self.wait(first, 8)
        self.wait(lambda: len(games) >= PROFILE_GAMES, seconds)
        return {i: g for i, g in games.items() if g["GameBrand"] == POLYTOPIA and g.get("StopTime")}

    def history(self, user):
        """(rating history, recent games) from a player's profile; the games only the first time."""
        if user in self.elo:
            return self.elo[user], {}
        try:
            games = self.recent_games(user, 3, lambda: user in self.elo)
        except SlowPage:
            games = {}
        return self.elo.setdefault(user, []), games

    def forget(self):
        """Clear what the site has stored in the browser, so that it loads everything again."""
        self.page.context.new_cdp_session(self.page).send("Storage.clearDataForOrigin", {
            "origin": SITE, "storageTypes": "indexeddb,local_storage,cache_storage,service_workers"})


class Collection:
    """The two tables on disk."""

    def __init__(self, data):
        self.data = data
        self.games = read(data / "games.csv", "game_id")
        self.tournaments = read(data / "tournaments.csv", "tournament_id")
        self.known = {r["source"][-36:] for r in self.games.values()}  # Challengermode's game IDs
        # Games with nothing to watch, such as forfeits, so that they are not opened every time.
        self.none_file = data / "no-replay.txt"
        self.none = set(self.none_file.read_text().split()) if self.none_file.exists() else set()
        self.settled = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S")
        self.added, self.problems = 0, []
        self.elsewhere = {}  # unread games on the profiles of players we looked up

    def seen(self, challenge_id):
        return challenge_id in self.known or challenge_id in self.none

    def save(self):
        self.none_file.write_text("".join(i + "\n" for i in sorted(self.none)))
        write(self.data / "games.csv", self.games, GAME_FIELDS, ("created_at", "game_id"))
        write(self.data / "tournaments.csv", self.tournaments, TOURNAMENT_FIELDS,
              ("started_at", "tournament_id"))

    def add(self, browser, challenge, ranks):
        """Read one game. False when its page did not load, None when it has no replay."""
        read_page = browser.results(challenge["Id"])
        if read_page is None:
            return False
        result, users, address = read_page
        gid = link_id(result.get("ReplayLink"))
        if not gid or result.get("CurrentTurnNumber") == "0":
            if (challenge.get("StopTime") or "9") < self.settled:
                self.none.add(challenge["Id"])
            return None
        space = re.search(r"/s/([^/]+)/games/", address)
        places = sorted(ranks[u] for u in users if u in ranks)
        elo = []
        for u in users:
            history, recent = browser.history(u)
            elo.append(rating_at(history, challenge["StartTime"]))
            self.elsewhere.update(recent)
        elo = sorted(elo) if elo and None not in elo else ["", ""]
        self.known.add(challenge["Id"])
        self.added += gid not in self.games
        self.games[gid] = {
            "game_id": gid, "url": f"https://share.polytopia.io/g/{gid}",
            "created_at": created_at(gid), "mode": result.get("GameMode", ""),
            "map_size": result.get("MapSize", ""), "teams": result.get("NumberOfTeams", ""),
            "turns": result.get("CurrentTurnNumber", ""),
            "top_players": len(places) if users else "", "best_rank": places[0] if places else "",
            "elo_high": elo[-1], "elo_low": elo[0],
            "space": space[1] if space else "", "tournament_id": challenge.get("TournamentId") or "",
            "tournament": re.sub(r" - Match \d+.*$", "", challenge.get("Name") or "").strip(),
            "source": f"{SITE}/s/{space[1]}/games/{challenge['Id']}" if space
                      else f"{SITE}/games/{challenge['Id']}"}
        return True


def top_players(browser, c, ranks, deadline, log):
    oldest = (datetime.now(timezone.utc) - timedelta(days=KEPT_DAYS)).strftime("%Y-%m-%d")
    before, start, unread = c.known | c.none, c.added, 0
    opened = set()
    for user, place in sorted(ranks.items(), key=lambda x: x[1]):
        if time.time() > deadline:
            log("Time limit reached; the next run continues from here.")
            break
        try:
            games = browser.recent_games(user)
        except SlowPage:
            games = {}
        if not games:
            c.problems.append(f"Top player {place}: no games loaded")
        if before and len(games) >= PROFILE_GAMES and not before & set(games):
            c.problems.append(f"Top player {place}: may have played more games than the profile shows")
        for i, g in games.items():
            if c.seen(i) or i in opened or (g["StartTime"] or "") < oldest:
                continue
            opened.add(i)
            unread += c.add(browser, g, ranks) is False
        c.save()
        if place % 10 == 0:
            log(f"Top {place} players read, {c.added - start} new games")
    if unread:
        c.problems.append(f"Top players: {unread} games did not load")


def run(browser, data, spaces, since, deadline, log=print):
    c = Collection(data)
    ranks = browser.ranking()
    top_players(browser, c, ranks, deadline, log)
    # Also read the spaces where the top players have been playing.
    spaces = list(dict.fromkeys(spaces + sorted(
        {g["space"] for g in c.games.values() if g["space"] and g["created_at"] >= since})))
    listed = 0
    for space in spaces:
        todo = {}
        for state in ("past", "ongoing"):
            try:
                todo.update(browser.tournaments(space, state, since))
            except SlowPage:
                c.problems.append(f"{space}: the {state} tournament list did not open")
        listed += len(todo)
        new = [i for i in todo if c.tournaments.get(i, {}).get("status") != "complete"]
        log(f"{space}: {len(todo)} tournaments since {since}, {len(new)} to read")
        for key in new:
            if time.time() > deadline:
                log("Time limit reached; the next run continues from here.")
                return c.added, c.problems
            try:
                t, played, missing = browser.games(space, key)
            except SlowPage:
                c.problems.append(f"{todo[key].get('Name')}: its page did not open")
                continue
            for i, g in played.items():
                if not c.seen(i):
                    missing += c.add(browser, g, ranks) is False
            links = sum(i in c.known for i in played)
            ended = (t.get("EndTime") or "")[:19]
            over = t["State"] == FINISHED and ended and ended < c.settled
            status = "partial" if missing else "complete" if over else "recent"
            if missing:
                c.problems.append(f"{t['Name']}: {missing} matches or games not read")
            c.tournaments[t["Id"]] = {
                "tournament_id": t["Id"], "space": space, "tournament": t["Name"].strip(),
                "started_at": (t["StartTime"] or "")[:19], "ended_at": ended, "games": len(played),
                "links": links, "status": status}
            log(f"  {(t['StartTime'] or '')[:10]} {t['Name'].strip()}: {len(played)} games, "
                f"{links} links, {status}")
            c.save()
    # Then what else the players of all these games have been playing, wherever that was.
    for i, g in list(c.elsewhere.items()):
        if time.time() > deadline:
            break
        if not c.seen(i) and (g["StartTime"] or "") >= since:
            if c.add(browser, g, ranks) is False:
                c.problems.append(f"{g['Name']}: did not load")
    log(f"{c.added} new games in all")
    c.save()
    if not listed:
        raise RuntimeError("No tournaments in any space: the site has probably changed")
    return c.added, c.problems


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=Path(__file__).parent / "data")
    p.add_argument("--spaces", nargs="+", default=SPACES)
    p.add_argument("--days", type=int, default=45, help="how far back to look (default 45)")
    p.add_argument("--minutes", type=float, default=150, help="stop starting tournaments after this")
    p.add_argument("--delay", type=float, default=1.0, help="seconds between pages")
    a = p.parse_args()
    from playwright.sync_api import sync_playwright
    since = (datetime.now(timezone.utc) - timedelta(days=a.days)).strftime("%Y-%m-%d")
    a.data.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        chrome = pw.chromium.launch()
        page = chrome.new_page(viewport={"width": 1400, "height": 1600})
        try:
            added, problems = run(Browser(page, a.delay), a.data, a.spaces, since,
                                  time.time() + a.minutes * 60,
                                  lambda s: print(s, flush=True))
        except Refused as e:
            sys.exit(f"Challengermode refused a page, so the run stopped: {e}")
        finally:
            chrome.close()
    print(f"{added} new games")
    for s in problems:
        print("INCOMPLETE", s)


if __name__ == "__main__":
    main()
