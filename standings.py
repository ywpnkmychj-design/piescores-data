"""NFL standings, playoff picture and playoff bracket for the Standings pages (Dec 2026).

Writes standings/current.json (and standings/{season}.json):
  teams: every team's record, points for / against, division, playoff seed, clinch mark and next game
  conferences: AFC / NFC with their divisions (best first) and all 16 teams in seed order
  bracket: the playoff bracket (who plays whom, scores once played); before the playoffs, "if the season ended today"

Records, seeds and clinch marks come from ESPN's public standings feed, which applies the NFL tiebreakers and
works out who has clinched. Schedules and playoff scores come from nflverse (games.csv). If ESPN can't be reached,
records and points are worked out from nflverse alone (seeds by record, no clinch marks) and marked as such.
Team codes follow nflverse (LA for the Rams, WAS for Washington), like the rest of Pie Scores.
"""
import datetime
import json
import os
import sys
import urllib.request

import pandas as pd

D = 'cache'
OUT = 'standings'
GAMES_URL = 'https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv'
ESPN = 'https://site.api.espn.com/apis/v2/sports/football/nfl/standings?level=3&season=%d'
ESPN_CODE = {'WSH': 'WAS', 'LAR': 'LA', 'JAC': 'JAX'}   # ESPN -> nflverse

DIVS = {
    'AFC': {'East': ['BUF', 'MIA', 'NE', 'NYJ'], 'North': ['BAL', 'CIN', 'CLE', 'PIT'],
            'South': ['HOU', 'IND', 'JAX', 'TEN'], 'West': ['DEN', 'KC', 'LV', 'LAC']},
    'NFC': {'East': ['DAL', 'NYG', 'PHI', 'WAS'], 'North': ['CHI', 'DET', 'GB', 'MIN'],
            'South': ['ATL', 'CAR', 'NO', 'TB'], 'West': ['ARI', 'LA', 'SF', 'SEA']},
}
NAMES = {
    'ARI': ('Arizona', 'Cardinals'), 'ATL': ('Atlanta', 'Falcons'), 'BAL': ('Baltimore', 'Ravens'), 'BUF': ('Buffalo', 'Bills'),
    'CAR': ('Carolina', 'Panthers'), 'CHI': ('Chicago', 'Bears'), 'CIN': ('Cincinnati', 'Bengals'), 'CLE': ('Cleveland', 'Browns'),
    'DAL': ('Dallas', 'Cowboys'), 'DEN': ('Denver', 'Broncos'), 'DET': ('Detroit', 'Lions'), 'GB': ('Green Bay', 'Packers'),
    'HOU': ('Houston', 'Texans'), 'IND': ('Indianapolis', 'Colts'), 'JAX': ('Jacksonville', 'Jaguars'), 'KC': ('Kansas City', 'Chiefs'),
    'LV': ('Las Vegas', 'Raiders'), 'LAC': ('Los Angeles', 'Chargers'), 'LA': ('Los Angeles', 'Rams'), 'MIA': ('Miami', 'Dolphins'),
    'MIN': ('Minnesota', 'Vikings'), 'NE': ('New England', 'Patriots'), 'NO': ('New Orleans', 'Saints'), 'NYG': ('New York', 'Giants'),
    'NYJ': ('New York', 'Jets'), 'PHI': ('Philadelphia', 'Eagles'), 'PIT': ('Pittsburgh', 'Steelers'), 'SF': ('San Francisco', '49ers'),
    'SEA': ('Seattle', 'Seahawks'), 'TB': ('Tampa Bay', 'Buccaneers'), 'TEN': ('Tennessee', 'Titans'), 'WAS': ('Washington', 'Commanders'),
}
CONF_OF = {t: c for c, ds in DIVS.items() for ts in ds.values() for t in ts}
DIV_OF = {t: d for c, ds in DIVS.items() for d, ts in ds.items() for t in ts}


def season_now():
    t = datetime.date.today()
    return t.year if t.month >= 6 else t.year - 1


def fetch(name, url):
    os.makedirs(D, exist_ok=True)
    path = os.path.join(D, name)
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (piescores.com data update)'})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
        with open(path, 'wb') as f:
            f.write(data)
        return path
    except Exception as e:
        print('  could not download', url, e)
        return path if os.path.exists(path) else None


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def code(abbr):
    return ESPN_CODE.get(abbr, abbr)


def from_espn(season):
    """Records, seeds and clinch marks from ESPN. Returns {team: {...}} or None."""
    try:
        req = urllib.request.Request(ESPN % season, headers={'User-Agent': 'Mozilla/5.0 (piescores.com data update)'})
        with urllib.request.urlopen(req, timeout=40) as r:
            js = json.load(r)
    except Exception as e:
        print('  ESPN standings not available:', e)
        return None
    teams = {}
    for conf in js.get('children', []):
        cab = conf.get('abbreviation', '')
        groups = conf.get('children') or [conf]
        for grp in groups:
            for e in (grp.get('standings') or {}).get('entries', []):
                t = code((e.get('team') or {}).get('abbreviation', ''))
                if t not in CONF_OF:
                    continue
                st = {}
                for s in e.get('stats', []):
                    st[s.get('name') or s.get('type')] = s
                v = lambda k: num((st.get(k) or {}).get('value'))
                dv = lambda k: (st.get(k) or {}).get('displayValue')
                cl = (st.get('clincher') or {})
                desc = (cl.get('description') or '').lower()
                mark = ''
                if dv('clinchDivisionDate') or 'division' in desc or 'home field' in desc or 'bye' in desc:
                    mark = 'y'
                elif dv('clinchPlayoffDate') or 'playoff' in desc and 'eliminat' not in desc or 'wild card' in desc or 'berth' in desc:
                    mark = 'x'
                elif 'eliminat' in desc or dv('eliminatedDate'):
                    mark = 'e'
                teams[t] = {
                    'w': int(v('wins') or 0), 'l': int(v('losses') or 0), 't': int(v('ties') or 0),
                    'pf': int(v('pointsFor') or 0), 'pa': int(v('pointsAgainst') or 0),
                    'seed': int(v('playoffSeed') or 0) or None, 'clinch': mark,
                    'home_field': 'home field' in desc or cl.get('displayValue') == '*',
                    'streak': dv('streak') or '', 'conf_check': cab,
                }
    if len(teams) < 32:
        print('  ESPN standings incomplete (%d teams)' % len(teams))
        return None
    return teams


def from_games(G):
    """Fallback: records and points from nflverse alone; seeds by record (no NFL tiebreakers)."""
    teams = {t: {'w': 0, 'l': 0, 't': 0, 'pf': 0, 'pa': 0, 'seed': None, 'clinch': '', 'home_field': False, 'streak': ''} for t in CONF_OF}
    done = G[(G.game_type == 'REG') & G.home_score.notna() & G.away_score.notna()]
    for g in done.itertuples():
        for t, us, them in ((g.home_team, g.home_score, g.away_score), (g.away_team, g.away_score, g.home_score)):
            if t not in teams:
                continue
            r = teams[t]
            r['pf'] += int(us); r['pa'] += int(them)
            r['w' if us > them else ('l' if us < them else 't')] += 1
    for conf, ds in DIVS.items():
        key = lambda t: (pct(teams[t]), teams[t]['pf'] - teams[t]['pa'])
        winners = sorted([max(ts, key=key) for ts in ds.values()], key=key, reverse=True)
        rest = sorted([t for ts in ds.values() for t in ts if t not in winners], key=key, reverse=True)
        for i, t in enumerate(winners + rest):
            teams[t]['seed'] = i + 1
    return teams


def pct(r):
    g = r['w'] + r['l'] + r['t']
    return (r['w'] + 0.5 * r['t']) / g if g else 0.0


def kickoff(g):
    try:
        return '%sT%s' % (g.gameday, g.gametime if isinstance(g.gametime, str) else '13:00')
    except Exception:
        return None


def next_games(G):
    """Each team's next unplayed game (regular season or playoffs)."""
    out = {}
    left = G[G.home_score.isna()].copy()
    left = left.sort_values(['gameday', 'gametime'])
    for g in left.itertuples():
        for t, opp, home in ((g.home_team, g.away_team, True), (g.away_team, g.home_team, False)):
            if t in out or t not in CONF_OF:
                continue
            out[t] = {'week': int(g.week), 'type': g.game_type, 'opp': opp, 'home': home, 'kick': kickoff(g),
                      'neutral': bool(getattr(g, 'location', '') == 'Neutral')}
    return out


ROUND = {'WC': 'wc', 'DIV': 'div', 'CON': 'con', 'SB': 'sb'}


def game_rec(g, seed):
    if g is None:
        return None
    played = pd.notna(g.home_score) and pd.notna(g.away_score)
    r = {'home': g.home_team, 'away': g.away_team, 'hs': seed.get(g.home_team), 'as': seed.get(g.away_team), 'week': int(g.week),
         'kick': kickoff(g), 'final': bool(played), 'neutral': bool(getattr(g, 'location', '') == 'Neutral')}
    if played:
        r['hsc'] = int(g.home_score); r['asc'] = int(g.away_score)
        r['win'] = g.home_team if g.home_score > g.away_score else g.away_team
    return r


def slot(home, away, seed):
    return {'home': home, 'away': away, 'hs': seed.get(home) if home else None, 'as': seed.get(away) if away else None,
            'kick': None, 'final': False, 'projected': True}


def bracket(G, conf_seeds, reg_done, teams=None, trust_seeds=True):
    """Playoff bracket: real games once nflverse has them, otherwise who would play whom from the current seeds."""
    P = G[G.game_type.isin(ROUND.keys())]
    if not trust_seeds:   # seeds worked out without the NFL tiebreakers: once the wild card games are set, read the seeds from them
        conf_seeds = dict(conf_seeds)
        for c, s in conf_seeds.items():
            wc = P[(P.game_type == 'WC') & (P.home_team.map(CONF_OF) == c)]
            if len(wc) != 3:
                continue
            order = {t: i for i, t in enumerate(s)}
            hosts = sorted(wc.itertuples(), key=lambda g: order.get(g.home_team, 99))
            in_wc = set(wc.home_team) | set(wc.away_team)
            dv = P[(P.game_type == 'DIV') & (P.home_team.map(CONF_OF) == c)]
            bye = [t for t in list(dv.home_team) + list(dv.away_team) if t not in in_wc]
            top = bye[0] if bye else [t for t in s if t not in in_wc][0]
            s7 = [top] + [g.home_team for g in hosts] + [g.away_team for g in reversed(hosts)]
            conf_seeds[c] = s7 + [t for t in s if t not in s7]
    seed = {}
    for c, s in conf_seeds.items():
        for i, t in enumerate(s[:7]):
            seed[t] = i + 1

    def find(rnd, teams=None, conf=None):
        x = P[P.game_type == rnd]
        if teams:
            x = x[(x.home_team.isin(teams)) & (x.away_team.isin(teams))]
        if conf:
            x = x[x.home_team.map(CONF_OF) == conf]
        return list(x.itertuples())

    out = {'projected': not reg_done, 'conf': {}}
    champs = {}
    for c, s in conf_seeds.items():
        s7 = s[:7]
        if len(s7) < 7:
            continue
        cb = {'bye': {'team': s7[0], 'seed': 1}, 'wc': [], 'div': [], 'con': None}
        # wild card: 2v7, 3v6, 4v5
        wc_winners = []
        for hi, lo in ((2, 7), (3, 6), (4, 5)):
            h, a = s7[hi - 1], s7[lo - 1]
            g = find('WC', [h, a])
            rec = game_rec(g[0], seed) if g else slot(h, a, seed)
            cb['wc'].append(rec)
            wc_winners.append(rec.get('win'))
        # divisional: the 1 seed hosts the lowest seed left; the other two winners meet
        real = find('DIV', conf=c)
        if real:
            recs = [game_rec(g, seed) for g in real]
            recs.sort(key=lambda r: min(r['hs'] or 9, r['as'] or 9))
            cb['div'] = recs
        else:
            if all(wc_winners):
                left = sorted(wc_winners, key=lambda t: seed[t])
                cb['div'] = [slot(s7[0], left[-1], seed), slot(left[0], left[1], seed)]
            else:
                cb['div'] = [slot(s7[0], None, seed), slot(None, None, seed)]
        real = find('CON', conf=c)
        if real:
            cb['con'] = game_rec(real[0], seed)
        else:
            dw = [r.get('win') for r in cb['div']]
            if all(dw):
                a, b = sorted(dw, key=lambda t: seed[t])
                cb['con'] = slot(a, b, seed)
            else:
                cb['con'] = slot(None, None, seed)
        champs[c] = (cb['con'] or {}).get('win')
        out['conf'][c] = cb
    real = find('SB')
    if real:
        out['sb'] = game_rec(real[0], seed)
    else:
        out['sb'] = slot(champs.get('NFC'), champs.get('AFC'), seed)
        out['sb']['neutral'] = True
    dates = {}
    for k in ROUND:
        x = P[P.game_type == k]
        if len(x):
            dates[ROUND[k]] = [str(x.gameday.min()), str(x.gameday.max())]
    # rounds not on the schedule yet: the usual pattern after the last regular-season Sunday
    # (wild card Saturday to Monday, divisional Saturday and Sunday, conference Sunday, Super Bowl two weeks later)
    reg = G[G.game_type == 'REG']
    expected = {}
    if len(reg):
        last = datetime.date.fromisoformat(str(reg.gameday.max()))
        sun = last + datetime.timedelta(days=(6 - last.weekday()) % 7)   # that week's Sunday
        d = lambda n: (sun + datetime.timedelta(days=n)).isoformat()
        guess = {'wc': [d(6), d(8)], 'div': [d(13), d(14)], 'con': [d(21), d(21)], 'sb': [d(35), d(35)]}
        for k, v in guess.items():
            if k not in dates:
                dates[k] = v
                expected[k] = True
    out['dates'] = dates
    out['dates_expected'] = expected
    return out


def main():
    season = int(sys.argv[1]) if len(sys.argv) > 1 else season_now()
    os.makedirs(OUT, exist_ok=True)
    path = fetch('games.csv', GAMES_URL)
    if not path:
        print('no schedule; stopping')
        return
    G = pd.read_csv(path, low_memory=False)
    G = G[G.season == season].copy()
    if not len(G):
        print('no games for', season)
        return
    reg = G[G.game_type == 'REG']
    reg_done = bool(len(reg) and reg.home_score.notna().all())
    src = 'espn'
    T = from_espn(season)
    if T is None:
        src = 'nflverse'
        T = from_games(G)
    nxt = next_games(G)
    played = reg[reg.home_score.notna()]
    week = int(played.week.max()) if len(played) else 0

    teams = {}
    for t, r in T.items():
        city, nick = NAMES[t]
        teams[t] = {
            'abbr': t, 'city': city, 'nick': nick, 'conf': CONF_OF[t], 'div': DIV_OF[t],
            'w': r['w'], 'l': r['l'], 't': r['t'], 'pct': round(pct(r), 3), 'pf': r['pf'], 'pa': r['pa'], 'diff': r['pf'] - r['pa'],
            'seed': r['seed'], 'clinch': r['clinch'], 'home_field': bool(r.get('home_field')), 'streak': r.get('streak', ''),
            'next': nxt.get(t),
        }
    conferences = {}
    for c, ds in DIVS.items():
        by_seed = sorted(ds and [t for ts in ds.values() for t in ts], key=lambda t: (teams[t]['seed'] or 99, -teams[t]['pct']))
        divs = {}
        for d, ts in ds.items():
            divs[d] = sorted(ts, key=lambda t: by_seed.index(t))   # the seeds already carry the tiebreakers
        for d, ts in divs.items():
            for i, t in enumerate(ts):
                teams[t]['divrank'] = i + 1
        conferences[c] = {'divisions': divs, 'seeds': by_seed}
    data = {
        'season': season, 'week': week, 'regular_season_done': reg_done, 'source': src,
        'updated': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'teams': teams, 'conferences': conferences,
        'bracket': bracket(G, {c: conferences[c]['seeds'] for c in conferences}, reg_done, trust_seeds=(src == 'espn')),
    }
    for name in (['current.json'] if season == season_now() else []) + ['%d.json' % season]:
        with open(os.path.join(OUT, name), 'w') as f:
            json.dump(data, f, separators=(',', ':'))
    print('standings: season %d through week %d from %s' % (season, week, src))


if __name__ == '__main__':
    main()
