"""Pie Scores player timelines for Splits (Dec 2026).

For every QB / RB / WR / TE / K, season by season and team by team:
  gp      games he played for that team (any snap, or any stat)
  tg      games that team played while he was on it (first to last week on its roster)
  first   first week on that team's roster that season, last = last week
  ir      True when he spent the whole stretch on injured reserve / reserve lists and played no game
  missed  weeks that team played while he was on its roster but he didn't play
Play-off rounds are weeks 19-22, like the rest of the site.

Writes timeline/timeline_<season>.json.gz and timeline/meta.json (a short hash per season, so the
plugin only downloads seasons that changed).

Usage: python timeline.py            current season, plus any past season (2016+) not built yet
       python timeline.py 2019 2020  just these seasons
"""
import json, os, sys, gzip, hashlib, datetime, re, urllib.request
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, 'cache')
OUT = os.path.join(HERE, 'timeline')
REL = 'https://github.com/nflverse/nflverse-data/releases/download'
FIRST = 2016
POS = {'QB', 'RB', 'FB', 'WR', 'TE', 'K'}
FIX = {'LA': 'LAR', 'STL': 'LAR', 'SD': 'LAC', 'OAK': 'LV'}
RESERVE = {'RES', 'NON', 'SUS', 'PUP', 'EXE'}   # injured reserve, non-football injury, suspended, PUP, exempt


def fetch(name, url):
    path = os.path.join(D, name)
    if not os.path.exists(path):
        os.makedirs(D, exist_ok=True)
        print('downloading', name, flush=True)
        urllib.request.urlretrieve(url, path)
    return path


def team(t):
    return FIX.get(t, t)


def build(season):
    ids = pd.read_csv(fetch('db_playerids.csv', 'https://raw.githubusercontent.com/dynastyprocess/data/master/files/db_playerids.csv'), low_memory=False)
    ro = pd.read_csv(fetch(f'roster_{season}.csv', f'{REL}/weekly_rosters/roster_weekly_{season}.csv'), low_memory=False)
    games = pd.read_csv(fetch('games.csv', 'https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv'), low_memory=False)
    reg_weeks = 17 if season <= 2020 else 18

    def site_week(wk, gt):   # play-off rounds -> 19..22
        return int(wk) if gt == 'REG' else 18 + (int(wk) - reg_weeks)

    # player IDs the same way update.py / advanced.py make them
    fd = {k: v for k, v in zip(ids.gsis_id, ids.fantasy_data_id) if isinstance(k, str) and pd.notna(v)}
    if 'fantasy_data_id' in ro.columns:
        fd.update({k: v for k, v in zip(ro.gsis_id, ro.fantasy_data_id) if isinstance(k, str) and pd.notna(v)})
    fd = {k: int(v) for k, v in fd.items()}

    def pid(gsis):
        if gsis in fd:
            return fd[gsis]
        digits = re.sub(r'\D', '', str(gsis))
        return 90000000 + int(digits[-7:] or 0)

    pfr2gsis = {k: v for k, v in zip(ids.pfr_id, ids.gsis_id) if isinstance(k, str) and isinstance(v, str)}
    if 'pfr_id' in ro.columns:
        pfr2gsis.update({k: v for k, v in zip(ro.pfr_id, ro.gsis_id) if isinstance(k, str) and isinstance(v, str)})

    # each team's game weeks this season (only games already played)
    g = games[(games.season == season) & games.home_score.notna()]
    team_weeks = {}
    for r in g.itertuples(index=False):
        w = site_week(r.week, r.game_type)
        for t in (team(r.home_team), team(r.away_team)):
            team_weeks.setdefault(t, set()).add(w)

    # who played: any stat line, or any snap
    played = set()   # (gsis, team, week)
    try:
        st = pd.read_csv(fetch(f'stats_player_week_{season}.csv', f'{REL}/stats_player/stats_player_week_{season}.csv'), low_memory=False,
                         usecols=lambda c: c in ('player_id', 'team', 'week', 'season_type'))
        for r in st.itertuples(index=False):
            if isinstance(r.player_id, str):
                played.add((r.player_id, team(r.team), site_week(r.week, 'REG' if r.season_type == 'REG' else 'POST')))
    except Exception as e:
        print('stats skipped', season, str(e)[:100])
    try:
        sn = pd.read_csv(fetch(f'snaps_{season}.csv', f'{REL}/snap_counts/snap_counts_{season}.csv'), low_memory=False)
        sn = sn[(sn.offense_snaps.fillna(0) + sn.defense_snaps.fillna(0) + sn.st_snaps.fillna(0)) > 0]
        for r in sn.itertuples(index=False):
            gs = pfr2gsis.get(r.pfr_player_id)
            if gs:
                played.add((gs, team(r.team), site_week(r.week, r.game_type)))
    except Exception as e:
        print('snaps skipped', season, str(e)[:100])

    ro = ro[ro.position.isin(POS) & ro.gsis_id.notna()].copy()
    ro['tm'] = ro.team.map(team)
    ro['wk'] = [site_week(w, gt) for w, gt in zip(ro.week, ro.game_type)]
    players = {}
    for (gs, tm), grp in ro.groupby(['gsis_id', 'tm']):
        grp = grp.sort_values('wk')
        weeks = [int(w) for w in grp.wk]
        stat = dict(zip(grp.wk.astype(int), grp.status))
        on = [w for w in weeks if stat.get(w) not in ('DEV', 'CUT', 'RET', 'TRD', 'TRC', 'TRT')]   # practice squad / gone don't count as on the team
        tw = sorted(w for w in team_weeks.get(tm, ()) if on and on[0] <= w <= on[-1])
        gp = sorted(w for w in tw if (gs, tm, w) in played)
        if not gp and not on:
            continue
        if not gp and not any(stat.get(w) in RESERVE for w in on):
            continue   # on the roster but never active, never hurt: not worth a line
        info = grp.iloc[-1]
        p = players.setdefault(str(pid(gs)), {'n': str(info.full_name), 'p': 'RB' if info.position == 'FB' else str(info.position), 's': []})
        res = [w for w in on if stat.get(w) in RESERVE]
        p['s'].append({'t': tm, 'gp': len(gp), 'tg': len(tw), 'first': on[0] if on else weeks[0], 'last': on[-1] if on else weeks[-1],
                       'ir': bool(not gp and res and len(res) >= max(1, len(on) // 2)),
                       'missed': [w for w in tw if w not in gp]})
    for p in players.values():
        p['s'].sort(key=lambda x: x['first'])
    return {'season': season, 'players': players, 'team_games': {t: sorted(w) for t, w in team_weeks.items()}}


def main():
    today = datetime.date.today()
    current = today.year if today.month >= 3 else today.year - 1
    os.makedirs(OUT, exist_ok=True)
    meta_path = os.path.join(OUT, 'meta.json')
    meta = json.load(open(meta_path)) if os.path.exists(meta_path) else {'seasons': {}}
    if len(sys.argv) > 1:
        seasons = [int(a) for a in sys.argv[1:]]
    else:
        seasons = [s for s in range(FIRST, current) if str(s) not in meta['seasons']] + [current]
    for s in seasons:
        try:
            data = build(s)
        except Exception as e:
            print('season', s, 'skipped:', str(e)[:160], flush=True)
            continue
        raw = json.dumps(data, separators=(',', ':'), sort_keys=True).encode()
        with open(os.path.join(OUT, f'timeline_{s}.json.gz'), 'wb') as fh:
            fh.write(gzip.compress(raw, mtime=0))
        meta['seasons'][str(s)] = hashlib.sha1(raw).hexdigest()[:12]
        print('season', s, 'players:', len(data['players']), flush=True)
        if s != current:   # past seasons: free the disk space on the runner
            for f in (f'snaps_{s}.csv', f'roster_{s}.csv', f'stats_player_week_{s}.csv'):
                try: os.remove(os.path.join(D, f))
                except OSError: pass
    meta['updated'] = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    json.dump(meta, open(meta_path, 'w'), indent=0, sort_keys=True)


if __name__ == '__main__':
    main()
