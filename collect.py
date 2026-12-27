"""Collect Polytopia replay links from public Challengermode tournament pages.

One signed-out headless browser opens pages one at a time and reads the data each page loads for
itself. It stops at the first sign of being refused (401, 403, 429) and never logs in. No player
names or profiles are saved.
"""
import argparse, base64, csv, json, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SITE = "https://www.challengermode.com"
SPACES = ["PolyChampions", "TLC", "Duelists", "Polytopia", "dasapiiandragons", "RoninPolychampions"]
POLYTOPIA = 87  # Challengermode's GameBrand
FINISHED = 7    # tournament State
GAME_FIELDS = ["game_id", "url", "created_at", "mode", "map_size", "teams", "turns", "space",
               "tournament_id", "tournament", "source"]
TOURNAMENT_FIELDS = ["tournament_id", "space", "tournament", "started_at", "ended_at", "games",
                     "links", "status"]
KINDS = ("tournament", "tournament_match2", "tournament_challenge2", "challenge", "default_game_results")
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
OLD_IN_A_ROW = 15  # listings are newest first, with a few out of place


class Refused(Exception):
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


def missing_matches(matches, challenge_ids):
    """What a stage page did not show us: gaps in match numbers, and games never loaded."""
    by_bracket = {}
    for m in matches:
        by_bracket.setdefault(m["BracketId"], set()).add(m["Ordinal"])
    gaps = sum(max(s) - len(s) for s in by_bracket.values())
    unseen = {c for m in matches for c in m.get("Challenge2Ids") or []} - set(challenge_ids)
    return gaps + len(unseen)


class Browser:
    """Keeps every object of the KINDS above by ID for the whole run: the site caches what it has
    loaded, so a later page showing the same object does not load it again."""

    def __init__(self, page, delay):
        self.page, self.delay = page, delay
        self.objects, self.searched, self.refused = {k: {} for k in KINDS}, False, None
        page.route("**/*", lambda r: r.abort() if r.request.resource_type in
                   ("image", "media", "font") else r.continue_())
        page.on("response", self._keep)

    def _keep(self, response):
        if "/SearchAggregation/" in response.url and response.ok:
            self.searched = True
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
        self.searched = False
        r = self.page.goto(SITE + path, wait_until="domcontentloaded", timeout=45000)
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
        self.page.mouse.wheel(0, 2500)
        self.page.wait_for_timeout(700)

    def tournaments(self, space, state, since):
        """Finished or running Polytopia tournaments of a space that started after `since`."""
        self.open(f"/s/{space}/tournaments?filter=%7B%22state%22%3A%22{state}%22%7D")
        found, still, loaded = {}, 0, self.objects["tournament"]
        ids = lambda: list(dict.fromkeys(re.findall(rf"/tournaments/({UUID})", " ".join(
            self.page.eval_on_selector_all("a[href*='/tournaments/']",
                                           "e => e.map(x => x.getAttribute('href'))")))))
        # The page also says "No tournaments" for a moment before its search has answered.
        self.wait(lambda: ids() or self.searched, 20)
        if not ids() and not self.wait(ids, 2):
            if self.searched and "No tournaments" in self.page.inner_text("body"):
                return {}
            raise RuntimeError(f"{space}: the {state} tournament list did not load")
        while still < 5:
            before = len(found)
            shown = ids()
            if not self.wait(lambda: all(i in loaded for i in shown), 20):
                raise RuntimeError(f"{space}: a tournament in the {state} list did not load")
            for i in shown:
                found.setdefault(i, loaded[i])
            still = still + 1 if len(found) == before else 0
            last = list(found.values())[-OLD_IN_A_ROW:]
            if len(last) == OLD_IN_A_ROW and all((t["StartTime"] or "9") < since for t in last):
                break
            self.scroll()
        return {i: t for i, t in found.items()
                if t["GameBrand"] == POLYTOPIA and (t["StartTime"] or "") >= since}

    def games(self, space, tournament):
        """(played games, how many we could not see) for every stage of a tournament."""
        brackets = tournament["Bracket2Ids"]
        slots, games = self.objects["tournament_challenge2"], self.objects["challenge"]
        matches = lambda: [m for m in self.objects["tournament_match2"].values()
                           if m["BracketId"] in brackets]
        for stage in range(1, len(brackets) + 1):
            self.open(f"/s/{space}/tournaments/{tournament['Id']}/matches/{stage}")
            rows = lambda: self.page.query_selector("div[data-index]")
            gone = lambda: "stage does not exist" in self.page.inner_text("body")
            self.wait(lambda: rows() or gone(), 15)
            if not rows():
                if gone():
                    break
                continue
            still, before = 0, -1
            while still < 3:
                self.wait(lambda: not missing_matches(matches(), slots), 2)
                still = still + 1 if len(matches()) == before else 0
                before = len(matches())
                self.scroll()
        ids = [slots[i]["ChallengeId"] for m in matches() for i in m.get("Challenge2Ids") or []
               if i in slots and slots[i].get("ChallengeId")]
        self.wait(lambda: all(i in games for i in ids), 5)
        missing = (missing_matches(matches(), slots) + sum(i not in games for i in ids)
                   + len(set(brackets) - {m["BracketId"] for m in matches()}))
        return {i: games[i] for i in ids if i in games and games[i].get("StopTime")}, missing

    def results(self, space, challenge_id):
        """The game's result fields, or None when the page did not load them."""
        self.open(f"/s/{space}/games/{challenge_id}")
        loaded = self.objects["default_game_results"]
        if not self.wait(lambda: challenge_id in loaded, 15):
            return None
        return {r["FieldName"]: r["DataJson"] for r in loaded[challenge_id].get("Results") or []}


def run(browser, data, spaces, since, deadline, log=print):
    games = read(data / "games.csv", "game_id")
    tournaments = read(data / "tournaments.csv", "tournament_id")
    sources = {r["source"] for r in games.values()}
    settled = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S")
    added, problems, listed = 0, [], 0

    def save():
        write(data / "games.csv", games, GAME_FIELDS, ("created_at", "game_id"))
        write(data / "tournaments.csv", tournaments, TOURNAMENT_FIELDS, ("started_at", "tournament_id"))

    for space in spaces:
        todo = {}
        for state in ("past", "ongoing"):
            todo.update(browser.tournaments(space, state, since))
        listed += len(todo)
        new = [t for i, t in todo.items() if tournaments.get(i, {}).get("status") != "complete"]
        log(f"{space}: {len(todo)} tournaments since {since}, {len(new)} to read")
        for t in new:
            if time.time() > deadline:
                log("Time limit reached; the next run continues from here.")
                return added, problems
            played, missing = browser.games(space, t)
            links = 0
            for cid in played:
                source = f"{SITE}/s/{space}/games/{cid}"
                if source in sources:
                    links += 1
                    continue
                result = browser.results(space, cid)
                if result is None:
                    missing += 1
                    continue
                gid = link_id(result.get("ReplayLink"))
                if not gid:
                    continue
                links += 1
                sources.add(source)
                added += gid not in games
                games[gid] = {
                    "game_id": gid, "url": f"https://share.polytopia.io/g/{gid}",
                    "created_at": created_at(gid), "mode": result.get("GameMode", ""),
                    "map_size": result.get("MapSize", ""), "teams": result.get("NumberOfTeams", ""),
                    "turns": result.get("CurrentTurnNumber", ""), "space": space,
                    "tournament_id": t["Id"], "tournament": t["Name"].strip(), "source": source}
            ended = (t.get("EndTime") or "")[:19]
            over = t["State"] == FINISHED and ended and ended < settled
            status = "partial" if missing else "complete" if over else "recent"
            if missing:
                problems.append(f"{t['Name']}: {missing} matches or games not read")
            tournaments[t["Id"]] = {
                "tournament_id": t["Id"], "space": space, "tournament": t["Name"].strip(),
                "started_at": (t["StartTime"] or "")[:19], "ended_at": ended, "games": len(played),
                "links": links, "status": status}
            log(f"  {(t['StartTime'] or '')[:10]} {t['Name'].strip()}: {len(played)} games, "
                f"{links} links, {status}")
            save()
    if not listed:
        raise RuntimeError("No tournaments in any space: the site has probably changed")
    return added, problems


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
