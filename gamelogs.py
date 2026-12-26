"""Game logs for the Pie Scores player pages (Dec 2026): every game of a player's career, week by week.

Writes gamelogs/<player id>.json (one small file per player, same player IDs as players.json.gz) and
gamelogs/_index.json (which seasons are done). The first run builds every season since 1999 for the players
the site covers (anyone who played in 2016 or later); after that each run only redoes the current season, and a
player's file is rewritten only when something in it changed.

Sources (nflverse, free): stats_player_week_YYYY.csv (each player's stats in each game, regular season and playoffs)
and games.csv (scores).
"""
import datetime
import json
import os
import re
import sys
import urllib.request

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, 'cache')
OUT = os.path.join(HERE, 'gamelogs')
REL = 'https://github.com/nflverse/nflverse-data/releases/download'
FIRST = int(os.environ.get('GAMELOG_FIRST', '1999'))
SITE_FROM = 2016
POS = {'QB', 'RB', 'FB', 'WR', 'TE', 'K'}
TEAM_FIX = {'LA': 'LAR', 'OAK': 'LV', 'SD': 'LAC', 'STL': 'LAR'}
ROUND = {'WC': 'WC', 'DIV': 'DIV', 'CON': 'CONF', 'SB': 'SB'}


def get(name, url, fresh=False):
    os.makedirs(D, exist_ok=True)
    path = os.path.join(D, name)
    if fresh or not os.path.exists(path):
        print('downloading', name, flush=True)
        urllib.request.urlretrieve(url, path)
    return path


def num(v):
    try:
        v = float(v)
        return 0.0 if v != v else v
    except Exception:
        return 0.0


def season_now():
    t = datetime.date.today()
    return t.year if t.month >= 9 else t.year - 1


def main(season):
    os.makedirs(OUT, exist_ok=True)
    idx_path = os.path.join(OUT, '_index.json')
    idx = json.load(open(idx_path)) if os.path.exists(idx_path) else {'built': []}
    built = set(idx.get('built', []))
    todo = [y for y in range(FIRST, season + 1) if y not in built or y == season]

    # player IDs: same rule as players.py / update.py
    ids = pd.read_csv(get('db_playerids.csv', 'https://raw.githubusercontent.com/dynastyprocess/data/master/files/db_playerids.csv'), low_memory=False)
    fd = {k: v for k, v in zip(ids.gsis_id, ids.fantasy_data_id) if isinstance(k, str) and pd.notna(v)}
    try:
        roster = pd.read_csv(get(f'roster_{season}.csv', f'{REL}/weekly_rosters/roster_weekly_{season}.csv'), low_memory=False)
        fd.update({k: v for k, v in zip(roster.gsis_id, roster.fantasy_data_id) if isinstance(k, str) and pd.notna(v)})
    except Exception as e:
        print('roster not used:', str(e)[:80])

    def pid(gsis):
        if gsis in fd:
            return int(fd[gsis])
        digits = re.sub(r'\D', '', str(gsis))
        return 90000000 + int(digits[-7:] or 0)

    games = pd.read_csv(get('games.csv', 'https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv'), low_memory=False)
    score = {}
    for g in games.itertuples(index=False):
        if pd.isna(g.home_score):
            continue
        score[(g.season, g.home_team, g.week)] = (int(g.home_score), int(g.away_score), g.game_type, 1)
        score[(g.season, g.away_team, g.week)] = (int(g.away_score), int(g.home_score), g.game_type, 0)

    logs = {}      # pid -> {season: [games]}
    covered = set()  # gsis ids that played 2016 or later
    for y in todo:
        try:
            df = pd.read_csv(get(f'stats_player_week_{y}.csv', f'{REL}/stats_player/stats_player_week_{y}.csv', fresh=(y == season)), low_memory=False)
        except Exception as e:
            print('no weekly file', y, str(e)[:80])
            continue
        for r in df.itertuples(index=False):
            g = getattr(r, 'player_id', None)
            pos = str(getattr(r, 'position', '') or '')
            pos = 'K' if pos == 'PK' else pos
            if not isinstance(g, str) or pos not in POS:
                continue
            if y >= SITE_FROM:
                covered.add(g)
            tm = str(getattr(r, 'team', '') or getattr(r, 'recent_team', '') or '')
            op = str(getattr(r, 'opponent_team', '') or '')
            wk = int(num(r.week))
            row = {'w': wk, 'tm': TEAM_FIX.get(tm, tm), 'op': TEAM_FIX.get(op, op), 'pos': pos}
            sc = score.get((y, tm, wk))
            if sc:
                row['pf'], row['pa'], gt, row['h'] = sc
                if gt != 'REG':
                    row['gt'] = ROUND.get(gt, gt)
            elif str(getattr(r, 'season_type', 'REG')) != 'REG':
                row['gt'] = 'POST'
            vals = {
                'cmp': r.completions, 'att': r.attempts, 'pyd': r.passing_yards, 'ptd': r.passing_tds, 'int': r.passing_interceptions,
                'car': r.carries, 'ryd': r.rushing_yards, 'rtd': r.rushing_tds,
                'tgt': r.targets, 'rec': r.receptions, 'reyd': r.receiving_yards, 'retd': r.receiving_tds,
                'fl': num(getattr(r, 'rushing_fumbles_lost', 0)) + num(getattr(r, 'receiving_fumbles_lost', 0)) + num(getattr(r, 'sack_fumbles_lost', 0)),
                'p2': getattr(r, 'passing_2pt_conversions', 0), 'r2': getattr(r, 'rushing_2pt_conversions', 0), 're2': getattr(r, 'receiving_2pt_conversions', 0),
                'sttd': getattr(r, 'special_teams_tds', 0), 'frtd': getattr(r, 'fumble_recovery_tds', 0),
                'fgm': getattr(r, 'fg_made', 0), 'fga': getattr(r, 'fg_att', 0), 'fglong': getattr(r, 'fg_long', 0),
                'xpm': getattr(r, 'pat_made', 0), 'xpa': getattr(r, 'pat_att', 0),
            }
            for k, v in vals.items():
                v = num(v)
                if v:
                    row[k] = int(v) if float(v).is_integer() else round(v, 1)
            ml = getattr(r, 'fg_made_list', '')
            if isinstance(ml, str) and ml.strip():
                row['fgl'] = [int(x) for x in re.findall(r'\d+', ml)]
            logs.setdefault(g, {}).setdefault(y, []).append(row)

    # write: merge each player's seasons into his file; only rewrite files that changed
    wrote = 0
    for g, by_y in logs.items():
        path = os.path.join(OUT, f'{pid(g)}.json')
        cur = {}
        if os.path.exists(path):
            try:
                cur = {int(k): v for k, v in json.load(open(path)).get('seasons', {}).items()}
            except Exception:
                cur = {}
        new = dict(cur)
        for y, rows in by_y.items():
            new[y] = sorted(rows, key=lambda x: (x['w'], x.get('gt', '')))
        if not any(y >= SITE_FROM for y in new):
            continue
        if new == cur:
            continue
        json.dump({'pid': pid(g), 'gsis': g, 'seasons': {str(k): new[k] for k in sorted(new)}}, open(path, 'w'), separators=(',', ':'))
        wrote += 1
    idx['built'] = sorted(built | set(todo))
    idx['updated'] = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    json.dump(idx, open(idx_path, 'w'))
    print('game logs: seasons', todo[0] if todo else '-', '-', todo[-1] if todo else '-', '| files written', wrote)


if __name__ == '__main__':
    main(int(sys.argv[1]) if len(sys.argv) > 1 else season_now())
