"""Finds the NFL's official YouTube highlight videos for each game (and, optionally, single scoring plays).

Only video IDs are stored; the videos stay on YouTube and are shown with YouTube's own embedded player.
Needs the YOUTUBE_API_KEY secret. Without it, nothing is looked up and the games are published as before.

Results are kept in highlights.json so each game is searched only until its video is found.
The free YouTube allowance is 10,000 units a day: a search costs 100, a video check 1. Each run stays under BUDGET.
"""
import datetime
import json
import os
import re
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, 'highlights.json')
NFL_CHANNEL = 'UCDVYQ4Zhbm3S2dlz7P1GBDg'   # youtube.com/@NFL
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


class Finder:
    def __init__(self):
        self.key = os.environ.get('YOUTUBE_API_KEY', '').strip()
        self.data = json.load(open(PATH)) if os.path.exists(PATH) else {}
        self.spent = 0
        self.log = []
        self.test_games = []   # game ids used by the play-clip test
        self.test_log = []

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

    def _search(self, q, after, before, n=10):
        res = self._get('search', {'part': 'snippet', 'channelId': NFL_CHANNEL, 'q': q, 'type': 'video',
                                   'maxResults': n, 'order': 'relevance',
                                   'publishedAfter': after.strftime('%Y-%m-%dT00:00:00Z'),
                                   'publishedBefore': before.strftime('%Y-%m-%dT00:00:00Z')}, 100)
        if res is None:
            return None
        return [{'id': it['id']['videoId'], 'title': it['snippet']['title']} for it in res.get('items', [])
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
            plays = rec.setdefault('plays', {})
            results = {}   # one search per player per game covers all of his touchdowns
            for sp in scoring_plays:
                if sp.get('kind') != 'touchdown':
                    continue   # touchdowns only: no field goal clips
                pid = str(sp['ScoringPlayID'])
                if (pid in plays and not testing) or not sp.get('name'):
                    continue
                if not testing and (now.date() - gameday).days > 4:
                    continue
                name = sp['name']
                if name not in results:
                    q = f'{name} touchdown'
                    results[name] = (q, self._search(q, gameday, gameday + datetime.timedelta(days=4), 10))
                q, found = results[name]
                if found is None:
                    if testing:
                        self.test_log.append({'game': game_id, 'play': pid, 'name': name, 'yards': sp.get('length'),
                                              'query': q, 'match': None, 'candidates': None,
                                              'note': 'not searched: YouTube allowance used up'})
                    continue
                taken = {v['id'] for k, v in plays.items() if v and k != pid}
                hit = next((v for v in found if v['id'] not in taken and self._play_match(v['title'], name, sp.get('length'))), None)
                plays[pid] = hit or False   # False = searched, no clip
                if testing:
                    self.test_log.append({'game': game_id, 'play': pid, 'name': name, 'yards': sp.get('length'), 'query': q,
                                          'match': hit, 'candidates': [v['title'] for v in found]})
        out = {}
        if rec.get('video'):
            out['Game'] = rec['video']
        if rec.get('plays'):
            p = {k: v for k, v in rec['plays'].items() if v}
            if p:
                out['Plays'] = p
        return out or None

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
        json.dump(self.data, open(PATH, 'w'), indent=0, sort_keys=True)
        if PLAY_TEST:
            found = sum(1 for t in self.test_log if t['match'])
            json.dump({'test': PLAY_TEST, 'games': self.test_games, 'touchdowns': len(self.test_log), 'with_clip': found,
                       'units_used': self.spent,
                       'errors': [x for x in self.log if x.startswith('YouTube error')], 'plays': self.test_log}, open(TEST_PATH, 'w'), indent=1)
        print(f'highlights: {self.spent} YouTube units used' + (''.join('\n  ' + x for x in self.log) if self.log else ''))
