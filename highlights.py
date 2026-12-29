"""Finds the NFL's official YouTube highlight videos for each game (and, optionally, single scoring plays).

Only video IDs are stored; the videos stay on YouTube and are shown with YouTube's own embedded player.
Needs the YOUTUBE_API_KEY secret. Without it, nothing is looked up and the games are published as before.

Results are kept in highlights.json so each game is searched only until its video is found.
The free YouTube allowance is 10,000 units a day: a search costs 100, a video check 1. Each run stays under BUDGET.
"""
import datetime
import html
from zoneinfo import ZoneInfo
import json
import os
import re
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, 'highlights.json')
NFL_CHANNEL = 'UCDVYQ4Zhbm3S2dlz7P1GBDg'   # youtube.com/@NFL
ESPN_CHANNEL = 'UCiWLfSweyRNmLpgEHekhoAg'   # youtube.com/@espn: backup for touchdowns the NFL channel has no clip for
# The daily allowance (10,000 units) resets at midnight Pacific. ESPN is searched only while the day's total stays
# well below it, and at most ESPN_DAY units a day (3 searches), one per game.
DAY_SAFE = 6000
ESPN_DAY = 300
BUDGET = int(os.environ.get('YT_BUDGET', '4500'))   # units per run (two runs a day)
RESERVE = 1600   # units kept for recent games in each run (about 15 games)
PLAYS = os.environ.get('HIGHLIGHT_PLAYS', '0') == '1'   # Phase 2: single-play clips (off until reviewed)
# Test run for single-play clips, e.g. "2026_15_4" = the first 4 games of 2026 Week 15 (touchdowns only).
# Writes play_test.json with every search and candidate title so the matches can be checked by hand.
PLAY_TEST = os.environ.get('HIGHLIGHT_PLAY_TEST', '').strip()
TEST_PATH = os.path.join(HERE, 'play_test.json')
API = 'https://www.googleapis.com/youtube/v3/'

NICK = {
    'ARI': 'Cardinals', 'ATL': 'Falcons', 'BAL': 'Ravens', 'BUF': 'Bills', 'CAR': 'Panthers', 'CHI': 'Bears',
    'CIN': 'Bengals', 'CLE': 'Browns', 'DAL': 'Cowboys', 'DEN': 'Broncos', 'DET': 'Lions', 'GB': 'Packers',
    'HOU': 'Texans', 'IND': 'Colts', 'JAX': 'Jaguars', 'KC': 'Chiefs', 'LV': 'Raiders', 'LAC': 'Chargers',
    'LAR': 'Rams', 'LA': 'Rams', 'MIA': 'Dolphins', 'MIN': 'Vikings', 'NE': 'Patriots', 'NO': 'Saints',
    'NYG': 'Giants', 'NYJ': 'Jets', 'PHI': 'Eagles', 'PIT': 'Steelers', 'SF': '49ers', 'SEA': 'Seahawks',
    'TB': 'Buccaneers', 'TEN': 'Titans', 'WAS': 'Commanders',
}

FALLBACK = 2   # per-player searches allowed per game for touchdowns the game search missed

# ---------- matching a short clip's title to a touchdown ----------
CLIP_SKIP = ('game highlights', 'highlights |', 'highlights vs', 'every throw', 'best plays', 'full game', 'the nfl report',
        'crazy ending', 'game picks', 'every catch', 'every run', 'top plays', 'mic\'d up', 'condensed')
CLIP_SCORE = ('touchdown', ' td', 'td!', 'td ', 'for 6', 'for six', 'another 6', 'scores', 'scoop and score', 'end zone',
         'endzone', 'to the house', 'house call', 'on the board', 'paydirt', 'pay dirt', 'pick-six', 'pick six', 'take the lead',
         'pylon', 'dives in', 'dives for', 'punches it in', 'plunges in', 'walks in', 'waltzes in', 'strolls in', 'sneaks in', 'qb sneak')
CLIP_PASS = (' to ', ' finds ', ' connects with ', ' hits ', ' lasers it to ', ' launches it and ', ' from ')
CLIP_SUFFIX = ('jr.', 'sr.', 'ii', 'iii', 'iv', 'v')

def _name_parts(name):
    w = [x for x in name.replace('.', '. ').split() if x.lower() not in CLIP_SUFFIX]
    first, last = w[0].lower(), w[-1].lower()
    pieces = re.split(r'[- ]', ' '.join(w))
    init = ''.join(p[0] for p in pieces if p).lower() if len(pieces) >= 3 else ''
    allw = [x for x in re.split(r'[- ]', name.replace('.', ' ')) if x]
    if not init and len(allw) >= 3:   # Marvin Harrison Jr. -> MHJ
        init = ''.join(x[0] for x in allw).lower()
    return first, last, init

def _find(t, word):
    m = re.search(r'(?<![a-z])' + re.escape(word) + r'(?![a-z])', t)
    return m.start() if m else -1

# what kind of touchdown a title describes: a catch, a run, or not said
CLIP_CATCH = ('td pass', 'touchdown pass', ' pass ', 'pass!', 'pass.', 'catch', 'grab', 'snag', 'hauls in', 'reels in', 'reception',
              'throw', 'dime', 'connects with', 'one-handed', 'over the middle', 'back shoulder')
CLIP_RUN = (' run', ' rush', 'runs ', 'runs!', 'rushing', 'scamper', 'carries', 'plunge', 'punches it in', 'dives in', 'dives for',
            'bulldoz', 'rumbles', 'bounces it', 'up the gut', 'sneak', 'walks in', 'waltzes in', 'jaunt', 'scoots')
ORD = {'1st': 1, 'first': 1, '2nd': 2, 'second': 2, '3rd': 3, 'third': 3, '4th': 4, 'fourth': 4}

def clip_how(title, name=''):
    t = ' ' + html.unescape(title).lower() + ' '
    c = any(w in t for w in CLIP_CATCH)
    _, last, _ = _name_parts(name) if name else ('', '', '')
    if last:   # "Goff to Gibbs", "Gibbs from Goff": a pass to this player
        nm = r'(?:' + re.escape(name.lower()) + '|' + re.escape(last) + r')'
        if (re.search(r'(?<![a-z])(?:to|finds|hits|connects with) ' + nm + r'(?![a-z])', t)
                or re.search(re.escape(last) + r'[^.!?]{0,25} from (?!\d|the |inside|out|deep|close)[a-z]', t)):
            c = True
    r = any(w in t for w in CLIP_RUN)
    if c and not r: return 'catch'
    if r and not c: return 'run'
    return None

def clip_ord(title):
    """'his 2nd for the day', 'second TD', 'hat trick' -> which of the player's touchdowns (1, 2, 3...), else None."""
    t = html.unescape(title).lower()
    if 'hat trick' in t or 'hat-trick' in t: return 3
    m = re.search(r'(?<![a-z0-9])(1st|first|2nd|second|3rd|third|4th|fourth)(?:\s+(?:td|touchdown|score|one|of the|for the|of his|on the))',
                  t) or re.search(r'(?:his|gets|grabs|scores|adds|with)\s+(?:his\s+)?(1st|first|2nd|second|3rd|third|4th|fourth)(?![a-z])', t)
    return ORD[m.group(1)] if m else None

def clip_score(title, name, yards, others, how=None):
    t = ' ' + html.unescape(title).lower() + ' '
    if any(s in t for s in CLIP_SKIP):
        return 0
    first, last, init = _name_parts(name)
    full = name.lower()
    if full in t: s, pos = 4, t.find(full)
    elif _find(t, last) >= 0: s, pos = 3, _find(t, last)
    elif init and _find(t, init) >= 0: s, pos = 3, _find(t, init)
    elif _find(t, first) >= 0 and len(first) >= 3: s, pos = 1, _find(t, first)   # first name alone (Dak, Puka) needs a scoring word
    else: return 0
    nums = [int(x) for x in re.findall(r'(\d+)[- ]?(?:yard|yd)', t)]
    if nums:
        if not yards or int(yards) not in nums: return 0
        s += 3
    if any(w in t for w in CLIP_SCORE) or clip_ord(title): s += 2
    if how in ('catch', 'run'):
        ch = clip_how(title, name)
        if ch and ch != how: return 0   # a TD pass clip is not his touchdown run, and the other way round
    # another scorer named after a passing verb that follows this name: the clip is that player's TD (this one threw it)
    for o in others:
        _, ol, _ = _name_parts(o)
        op = _find(t, ol)
        if op > pos and any(v in t[pos:op + 1] for v in CLIP_PASS):
            return 0
    return s

def clip_assign(plays, pool, all_names, used=(), times=None, nth=None):
    """plays: [(pid, name, yards, how)], pool: {vid: title}. Greedy best pairs. For a player with 2+ TDs a clip must
    say which one: the distance, the kind (a catch vs a run), or the order ("his 2nd for the day")."""
    plays = [tuple(p) + (None,) * (4 - len(p)) for p in plays]
    names = list(all_names)
    count = {n: names.count(n) for n in names}
    order = dict(nth or {})   # pid -> 1, 2, 3 for each of a player's touchdowns (scoring play IDs run in game order)
    for n in ([] if nth else set(names)):
        mine = sorted([p for p in plays if p[1] == n], key=lambda p: int(p[0]) if str(p[0]).isdigit() else 0)
        for i, p in enumerate(mine, 1):
            order[p[0]] = i
    mine_of = {n: [p for p in plays if p[1] == n] for n in set(names)}

    def fits(title, pid, n, y, how):
        """Could this clip be this touchdown? (not another of the same player's)"""
        s = clip_score(title, n, y, [o for o in names if o != n], how if count[n] > 1 else None)
        if s < 3: return 0
        k = clip_ord(title)
        if k and count[n] > 1 and order.get(pid) and k != order[pid]: return 0
        return s

    def says_which(title, pid, n):
        """Only one of the player's touchdowns fits this clip."""
        if re.search(r'\d+[- ]?(?:yard|yd)', title.lower()): return True
        return [q[0] for q in mine_of[n] if fits(title, q[0], n, q[2], q[3])] == [pid]

    pairs = []
    for pid, n, y, how in plays:
        for vid, title in pool.items():
            s = fits(title, pid, n, y, how)
            if not s: continue
            if count[n] > 1 and not says_which(title, pid, n): continue   # which of his TDs? unknown
            pairs.append((s, pid, vid))
    pairs.sort(reverse=True)
    out, used = {}, set(used)
    for s, pid, vid in pairs:
        if pid in out or vid in used: continue
        out[pid] = vid; used.add(vid)
    # a player with 2+ TDs whose clips don't say which: if there is one scoring clip per touchdown,
    # match them in order (the NFL posts each clip minutes after the play, so the earlier clip is the earlier TD)
    times = times or {}
    for n in [x for x in dict.fromkeys(names) if count[x] > 1]:
        open_ = sorted([(pid, y, how) for pid, nn, y, how in plays if nn == n and pid not in out],
                       key=lambda p: int(p[0]) if str(p[0]).isdigit() else 0)
        if len(open_) < 2:
            continue
        others = [o for o in names if o != n]
        c = [vid for vid, t in pool.items() if vid not in used and clip_score(t, n, None, others) >= 5]
        if len(c) == len(open_) and all(times.get(v) for v in c):
            z = list(zip(open_, sorted(c, key=lambda v: times[v])))
            if all(fits(pool[vid], pid, n, y, how) for (pid, y, how), vid in z):
                for (pid, _, _), vid in z:
                    out[pid] = vid; used.add(vid)
    # otherwise one clip that doesn't say which TD: show it on each of his touchdowns it could be
    # (never on one it can't be: a TD pass clip stays off his touchdown run)
    loose = {}
    for pid, n, y, how in plays:
        if pid in out or count[n] < 2: continue
        c = [(fits(t, pid, n, y, how), vid) for vid, t in pool.items() if vid not in used]
        c = [x for x in c if x[0] >= 3]
        if c:
            loose.setdefault(n, max(c)[1])
            if fits(pool[loose[n]], pid, n, y, how):
                out[pid] = loose[n]
    used.update(loose.values())
    return out


def clip_conflict(title, name, how, k):
    """A stored clip that turns out to be another play (kind or order says so): look again."""
    ch = clip_how(title, name or '')
    if how in ('catch', 'run') and ch and ch != how: return True
    o = clip_ord(title)
    return bool(o and k and o != k)


class Finder:
    def __init__(self):
        self.key = os.environ.get('YOUTUBE_API_KEY', '').strip()
        self.data = json.load(open(PATH)) if os.path.exists(PATH) else {}
        # YouTube units used today (all runs), kept in highlights.json under "_usage"
        today = datetime.datetime.now(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d')
        u = self.data.get('_usage') if isinstance(self.data.get('_usage'), dict) else {}
        self.usage = u if u.get('day') == today else {'day': today, 'units': 0, 'espn': 0}
        self.data['_usage'] = self.usage
        self.espn_spent = 0
        self.spent = 0
        self.log = []
        self.test_games = []   # game ids used by the play-clip test
        self.test_log = []
        self.test_pools = {}

    # ---------- YouTube calls ----------
    def _get(self, endpoint, params, cost):
        if not self.key or self.spent + cost > BUDGET:
            return None
        params = dict(params, key=self.key)
        url = API + endpoint + '?' + urllib.parse.urlencode(params)
        self.spent += cost
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                return json.load(r)
        except Exception as e:   # quota used up, network trouble: stop searching for this run
            self.log.append(f'YouTube error: {str(e)[:120]}')
            self.spent = BUDGET
            return None

    def espn_ok(self):
        """Room for one more ESPN search today, keeping the day's total well under the allowance?"""
        return (self.key and self.spent + 100 <= BUDGET
                and self.usage.get('units', 0) + self.spent + 100 <= DAY_SAFE
                and self.usage.get('espn', 0) + self.espn_spent + 100 <= ESPN_DAY)

    def _search(self, q, after, before, n=10, channel=NFL_CHANNEL):
        res = self._get('search', {'part': 'snippet', 'channelId': channel, 'q': q, 'type': 'video',
                                   'maxResults': n, 'order': 'relevance',
                                   'publishedAfter': after.strftime('%Y-%m-%dT00:00:00Z'),
                                   'publishedBefore': before.strftime('%Y-%m-%dT00:00:00Z')}, 100)
        if res is None:
            return None
        return [{'id': it['id']['videoId'], 'title': it['snippet']['title'], 'at': it['snippet'].get('publishedAt', '')}
                for it in res.get('items', [])
                if it.get('id', {}).get('videoId')]

    def _embeddable(self, vid):
        res = self._get('videos', {'part': 'status', 'id': vid}, 1)
        try:
            return bool(res['items'][0]['status']['embeddable'])
        except Exception:
            return True   # unknown: try the embed; the page falls back to a YouTube link

    # ---------- matching ----------
    @staticmethod
    def _game_match(title, away, home):
        t = title.lower()
        return (NICK.get(away, away).lower() in t and NICK.get(home, home).lower() in t
                and 'highlight' in t and 'preseason' not in t)

    @staticmethod
    def _play_match(title, name, length):
        t = title.lower()
        last = name.split(' ')[-1].lower() if name else ''
        if name.split(' ')[-1] in ('Jr.', 'Sr.', 'II', 'III', 'IV') and len(name.split(' ')) > 2:
            last = name.split(' ')[-2].lower()
        if not last or last not in t:
            return False
        nums = [int(x) for x in re.findall(r'(\d+)[- ]?(?:yard|yd)', t)]
        if nums and length and int(length) not in nums:
            return False   # the title names a different distance: another play
        return any(w in t for w in ('touchdown', ' td', 'td ', 'field goal', 'pick-six', 'pick six', 'return'))

    # ---------- per game ----------
    def due(self, rec, gameday, now):
        """Look again? Recent games (last 7 days): at most once every 10 hours. Older games (backfill): one search
        ever, and only from spare allowance, so this week's games always have room."""
        if (now.date() - gameday).days > 7:
            return rec.get('tries', 0) == 0 and self.spent + 101 <= BUDGET - RESERVE
        last = rec.get('last')
        if not last:
            return True
        return (now - datetime.datetime.strptime(last, '%Y-%m-%dT%H:%M:%SZ')).total_seconds() > 10 * 3600

    def game(self, game_id, away, home, week, gameday, scoring_plays):
        """Returns what to attach to the game file (or None). Searches only when needed and within budget."""
        now = datetime.datetime.utcnow()
        rec = self.data.setdefault(game_id, {})
        if 'video' not in rec and self.key and self.due(rec, gameday, now):
            found = self._search(f'{NICK.get(away, away)} vs. {NICK.get(home, home)} Game Highlights Week {week}',
                                 gameday, gameday + datetime.timedelta(days=10), 10)
            if found is not None:
                rec['last'] = now.strftime('%Y-%m-%dT%H:%M:%SZ')
                rec['tries'] = rec.get('tries', 0) + 1
                hit = next((v for v in found if self._game_match(v['title'], away, home)), None)
                if hit:
                    hit['embeddable'] = self._embeddable(hit['id'])
                    rec['video'] = hit
                    self.log.append(f'{game_id}: {hit["title"]}')
        testing = self._in_test(game_id)
        if (PLAYS or testing) and self.key:
            self._plays(rec, game_id, away, home, gameday, scoring_plays, testing, now)
        out = {}
        if rec.get('video'):
            out['Game'] = rec['video']
        if rec.get('plays'):
            p = {k: v for k, v in rec['plays'].items() if v}
            if p:
                out['Plays'] = p
        return out or None

    def _plays(self, rec, game_id, away, home, gameday, scoring_plays, testing, now):
        """Touchdown clips. One wide search per game (50 results), then a search per player only for the
        touchdowns still without a clip (at most FALLBACK per game). Field goals are never looked up.
        The NFL posts some clips hours after the game, so touchdowns still without one are looked for again
        (at most 3 tries per game, 8+ hours apart, within 4 days of the game)."""
        plays = rec.setdefault('plays', {})
        tds = [sp for sp in scoring_plays if sp.get('kind') == 'touchdown' and sp.get('name')]
        names = [sp['name'] for sp in tds]
        # stored clips that the title shows are another play (a TD pass clip on a touchdown run, "his 2nd" on his 1st): look again
        nth, seen = {}, {}
        for sp in sorted(tds, key=lambda x: int(x['ScoringPlayID'])):
            seen[sp['name']] = seen.get(sp['name'], 0) + 1
            nth[str(sp['ScoringPlayID'])] = seen[sp['name']]
        dropped = False
        for sp in tds:
            pid = str(sp['ScoringPlayID']); v = plays.get(pid)
            if v and names.count(sp['name']) > 1 and clip_conflict(v.get('title', ''), sp['name'], sp.get('how'), nth[pid]):
                plays.pop(pid); dropped = True
        if dropped and not testing:
            rec['plays_tries'] = min(rec.get('plays_tries', 0), 2)   # at least one more look
            rec.pop('plays_last', None)
        if testing:
            todo = tds
        else:
            todo = [sp for sp in tds if not plays.get(str(sp['ScoringPlayID']))]
            if not todo or (now.date() - gameday).days > 4 or rec.get('plays_tries', 0) >= 3:
                return
            last = rec.get('plays_last')
            if last and (now - datetime.datetime.strptime(last, '%Y-%m-%dT%H:%M:%SZ')).total_seconds() < 8 * 3600:
                return
        end = gameday + datetime.timedelta(days=4)
        used = set() if testing else {v['id'] for v in plays.values() if v}
        pool, stage, times = {}, {}, {}
        q = f'{NICK.get(away, away)} {NICK.get(home, home)} touchdown'
        found = self._search(q, gameday, end, 50)
        if found is None:
            if testing:
                self.test_log.append({'game': game_id, 'note': 'not searched: YouTube allowance used up'})
            return
        rec['plays_last'] = now.strftime('%Y-%m-%dT%H:%M:%SZ')
        rec['plays_tries'] = rec.get('plays_tries', 0) + 1
        pool.update({v['id']: v['title'] for v in found})
        times.update({v['id']: v.get('at', '') for v in found})
        res = clip_assign([(str(sp['ScoringPlayID']), sp['name'], sp.get('length'), sp.get('how')) for sp in todo], pool, names, used, times, nth)
        for pid in res:
            stage[pid] = 'game search'
        searched = []
        for sp in todo:
            pid, name = str(sp['ScoringPlayID']), sp['name']
            if pid in res or name in searched or len(searched) >= FALLBACK:
                continue
            more = self._search(f'{name} touchdown', gameday, end, 10)
            if more is None:
                break
            searched.append(name)
            pool.update({v['id']: v['title'] for v in more})
            times.update({v['id']: v.get('at', '') for v in more})
            res = clip_assign([(str(s2['ScoringPlayID']), s2['name'], s2.get('length'), s2.get('how')) for s2 in todo], pool, names, used, times, nth)
            for p2 in res:
                stage.setdefault(p2, 'player search')
        # ESPN backup: one search per game, for a touchdown still without a clip, only while the day has room
        left = [sp for sp in todo if str(sp['ScoringPlayID']) not in res]
        if left and not testing and self.espn_ok():
            name = left[0]['name']
            more = self._search(f'{name} touchdown', gameday, end, 10, ESPN_CHANNEL)
            if more is not None:
                self.espn_spent += 100
                self.log.append(f'ESPN search for {name} ({game_id})')
                pool.update({v['id']: v['title'] for v in more})
                times.update({v['id']: v.get('at', '') for v in more})
                res = clip_assign([(str(s2['ScoringPlayID']), s2['name'], s2.get('length'), s2.get('how')) for s2 in todo], pool, names, used, times, nth)
                for p2 in res:
                    stage.setdefault(p2, 'ESPN search')
        for sp in todo:
            pid = str(sp['ScoringPlayID'])
            hit = {'id': res[pid], 'title': pool[res[pid]], 'player': sp.get('player')} if pid in res else None
            plays[pid] = hit or False   # False = searched, no clip
            if testing:
                self.test_log.append({'game': game_id, 'play': pid, 'name': sp['name'], 'yards': sp.get('length'),
                                      'match': hit, 'found_by': stage.get(pid)})
        if testing:
            self.test_pools[game_id] = {'game_search': q, 'player_searches': searched, 'titles': sorted(set(pool.values()))}

    def _in_test(self, game_id):
        if not PLAY_TEST:
            return False
        try:
            season, week, n = PLAY_TEST.split('_')
        except ValueError:
            return False
        if not game_id.startswith(f'{season}_{int(week):02d}_'):
            return False
        if game_id in self.test_games:
            return True
        if len(self.test_games) >= int(n):
            return False
        self.test_games.append(game_id)
        return True

    def save(self):
        self.usage['units'] = self.usage.get('units', 0) + self.spent
        self.usage['espn'] = self.usage.get('espn', 0) + self.espn_spent
        self.data['_usage'] = self.usage
        json.dump(self.data, open(PATH, 'w'), indent=0, sort_keys=True)
        if PLAY_TEST:
            found = sum(1 for t in self.test_log if t.get('match'))
            json.dump({'test': PLAY_TEST, 'games': self.test_games, 'touchdowns': sum(1 for t in self.test_log if 'play' in t), 'with_clip': found,
                       'units_used': self.spent,
                       'errors': [x for x in self.log if x.startswith('YouTube error')], 'plays': self.test_log,
                       'pools': self.test_pools}, open(TEST_PATH, 'w'), indent=1)
        print(f'highlights: {self.spent} YouTube units used' + (''.join('\n  ' + x for x in self.log) if self.log else ''))
