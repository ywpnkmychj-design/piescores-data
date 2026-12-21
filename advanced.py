"""Pie Scores advanced receiving / rushing stats (Dec 2026).

From the free nflverse play-by-play, per player and week:
  ay      air yards on targets (how far the pass travelled past the line of scrimmage)
  deep    targets thrown 20+ yards downfield
  rz_tgt  targets on plays starting inside the opponent's 20
  ez_tgt  targets thrown into the end zone (air yards reach the goal line)
  rz_car  carries starting inside the opponent's 20
  gl_car  carries starting at the opponent's 5 or closer
  tgt     targets counted the same way (for aDOT)
Two-point tries and plays wiped out by penalties are left out, like the official stats.

Writes advanced/advanced_<season>.json.gz and advanced/meta.json (a short hash per season,
so the plugin only downloads seasons that changed).

Usage: python advanced.py            current season, plus any past season (2016+) not built yet
       python advanced.py 2019 2020  just these seasons
"""
import json, os, sys, gzip, hashlib, datetime, re, urllib.request
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, 'cache')
OUT = os.path.join(HERE, 'advanced')
REL = 'https://github.com/nflverse/nflverse-data/releases/download'
FIRST = 2016
COLS = ['ay', 'deep', 'rz_tgt', 'ez_tgt', 'rz_car', 'gl_car', 'tgt']
USE = ['season', 'week', 'season_type', 'play_type', 'pass_attempt', 'sack', 'rush_attempt', 'two_point_attempt',
       'receiver_player_id', 'rusher_player_id', 'air_yards', 'yardline_100', 'posteam']


def fetch(name, url):
    path = os.path.join(D, name)
    if not os.path.exists(path):
        os.makedirs(D, exist_ok=True)
        print('downloading', name, flush=True)
        urllib.request.urlretrieve(url, path)
    return path


def id_map(season):
    ids = pd.read_csv(fetch('db_playerids.csv', 'https://raw.githubusercontent.com/dynastyprocess/data/master/files/db_playerids.csv'), low_memory=False)
    fd = {k: v for k, v in zip(ids.gsis_id, ids.fantasy_data_id) if isinstance(k, str) and pd.notna(v)}
    try:
        ro = pd.read_csv(fetch(f'roster_{season}.csv', f'{REL}/weekly_rosters/roster_weekly_{season}.csv'), low_memory=False)
        if 'fantasy_data_id' in ro.columns:
            fd.update({k: v for k, v in zip(ro.gsis_id, ro.fantasy_data_id) if isinstance(k, str) and pd.notna(v)})
    except Exception as e:
        print('roster skipped', season, str(e)[:80])
    fd = {k: int(v) for k, v in fd.items()}

    def pid(gsis):   # same rule as update.py
        if gsis in fd:
            return fd[gsis]
        digits = re.sub(r'\D', '', str(gsis))
        return 90000000 + int(digits[-7:] or 0)
    return pid


def build(season):
    pbp = pd.read_csv(fetch(f'pbp_{season}.csv.gz', f'{REL}/pbp/play_by_play_{season}.csv.gz'),
                      low_memory=False, usecols=lambda c: c in USE)
    pbp = pbp[pbp.play_type.isin(['pass', 'run']) & (pbp.two_point_attempt.fillna(0) != 1)].copy()
    reg_weeks = 17 if season <= 2020 else 18
    # the site stores play-off rounds as weeks 19-22 (Wild Card .. Super Bowl)
    pbp['wk'] = pbp.week.where(pbp.season_type == 'REG', 18 + (pbp.week - reg_weeks))
    yl = pbp.yardline_100

    t = pbp[(pbp.pass_attempt == 1) & (pbp.sack.fillna(0) != 1) & pbp.receiver_player_id.notna()].copy()
    t['ay'] = t.air_yards.fillna(0)
    t['deep'] = (t.air_yards >= 20).astype(int)
    t['rz_tgt'] = (t.yardline_100 <= 20).astype(int)
    t['ez_tgt'] = (t.air_yards.notna() & (t.air_yards >= t.yardline_100)).astype(int)
    t['tgt'] = 1
    rec = t.groupby(['wk', 'receiver_player_id', 'posteam'])[['ay', 'deep', 'rz_tgt', 'ez_tgt', 'tgt']].sum()

    r = pbp[(pbp.rush_attempt == 1) & pbp.rusher_player_id.notna()].copy()
    r['rz_car'] = (r.yardline_100 <= 20).astype(int)
    r['gl_car'] = (r.yardline_100 <= 5).astype(int)
    car = r.groupby(['wk', 'rusher_player_id', 'posteam'])[['rz_car', 'gl_car']].sum()

    rec.index.names = car.index.names = ['wk', 'gsis', 'team']
    allp = rec.join(car, how='outer').fillna(0).reset_index()
    pid = id_map(season)
    weeks = {}
    for row in allp.itertuples(index=False):
        vals = [round(float(getattr(row, c)), 1) if c == 'ay' else int(getattr(row, c)) for c in COLS]
        if not any(vals):
            continue
        team = {'LA': 'LAR', 'STL': 'LAR', 'SD': 'LAC', 'OAK': 'LV'}.get(row.team, row.team)
        weeks.setdefault(str(int(row.wk)), {})[str(pid(row.gsis))] = [team] + vals
    return {'season': season, 'cols': ['team'] + COLS, 'weeks': weeks}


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
        with open(os.path.join(OUT, f'advanced_{s}.json.gz'), 'wb') as fh:
            fh.write(gzip.compress(raw, mtime=0))
        meta['seasons'][str(s)] = hashlib.sha1(raw).hexdigest()[:12]
        print('season', s, 'weeks:', len(data['weeks']), 'players:', sum(len(w) for w in data['weeks'].values()), flush=True)
        if s != current:   # past seasons: free the disk space on the runner
            for f in (f'pbp_{s}.csv.gz', f'roster_{s}.csv'):
                try: os.remove(os.path.join(D, f))
                except OSError: pass
    meta['updated'] = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    json.dump(meta, open(meta_path, 'w'), indent=0, sort_keys=True)


if __name__ == '__main__':
    main()
