"""Builds players.json.gz for the Pie Scores player pages: bio, contract, career stats by season, and depth charts.

Sources (all nflverse, free): players.csv (bio, draft), stats_player_reg_YYYY.csv (season totals since 1999),
historical_contracts.parquet (OverTheCap contract data), depth_charts_YYYY.csv (current depth charts).
Player numbers match the site's (SportsDataIO / FantasyData IDs where known), so a player keeps one ID for his whole career.
Only offensive skill players and kickers who played in 2016 or later are included.
"""
import datetime
import gzip
import hashlib
import json
import os
import re
import sys
import urllib.request

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, 'cache')
REL = 'https://github.com/nflverse/nflverse-data/releases/download'
OUT = os.path.join(HERE, 'players.json.gz')
META = os.path.join(HERE, 'players_meta.json')
FIRST = 1999      # oldest season nflverse has
SITE_FROM = 2016  # players must have played in this season or later
POS = {'QB', 'RB', 'FB', 'WR', 'TE', 'K'}
TEAM_FIX = {'LA': 'LAR', 'OAK': 'LV', 'SD': 'LAC', 'STL': 'LAR'}


def get(name, url, fresh=False):
    os.makedirs(D, exist_ok=True)
    path = os.path.join(D, name)
    if fresh or not os.path.exists(path):
        print('downloading', name, flush=True)
        urllib.request.urlretrieve(url, path)
    return path


def num(v, d=0):
    try:
        f = float(v)
        return d if f != f else f   # NaN -> default
    except (TypeError, ValueError):
        return d


def contract_years(hist, season):
    """Year-by-year cap view of one contract (OverTheCap season_history), from `season` on.
    Dead money if released before a season counts: the remaining signing-bonus charges, the remaining charges of option
    bonuses ALREADY PAID (an option bonus that would be paid later is never paid if he is cut first), and guaranteed
    cash still owed (OverTheCap's guaranteed_salary includes guaranteed bonuses due that year, so each bonus is counted once).
    Void years (placeholder seasons that exist only to spread bonus charges) are included in the charges but not shown.
    A June 1 release puts only that season's charges on that season's cap; the rest moves to the next season."""
    rows = sorted([h for h in hist if str(h.get('year', '')).isdigit()], key=lambda h: int(h['year']))
    if not rows:
        return [], None
    last = int(rows[-1]['year'])
    # split the option-bonus charges into the separate bonuses (each paid in the year its charges start, spread over up to 5 years)
    bonuses = []
    for h in rows:
        y = int(h['year'])
        have = sum(b['per'] for b in bonuses if b['start'] <= y <= b['end'])
        extra = num(h.get('option_bonus')) - have
        if extra > 0.005:
            bonuses.append({'start': y, 'per': extra, 'end': min(y + 4, last)})
    def opt_charge(y, paid_before):
        return sum(b['per'] for b in bonuses if b['start'] < paid_before and b['start'] <= y <= b['end'])
    fut = [h for h in rows if int(h['year']) >= season]
    out_rows, out = [], None
    for i, h in enumerate(fut):
        y = int(h['year'])
        cap, base = num(h.get('cap_number')), num(h.get('base_salary'))
        if cap <= 0 or base >= 99 or cap < base * 0.99:
            continue   # void / placeholder year
        rest = fut[i:]
        sign_left = sum(num(x.get('prorated_bonus')) for x in rest)
        opt_left = sum(opt_charge(int(x['year']), y) for x in rest)
        gtd_left = sum(num(x.get('guaranteed_salary')) for x in rest)
        dead = sign_left + opt_left + gtd_left
        # June 1 release: only this season's charges (and this season's guaranteed cash) hit this season
        dead_now_j1 = num(h.get('prorated_bonus')) + opt_charge(y, y) + num(h.get('guaranteed_salary'))
        dead_next_j1 = dead - dead_now_j1
        save, save_j1 = cap - dead, cap - dead_now_j1
        out_rows.append({'y': y, 'cap': round(cap, 3), 'pct': round(num(h.get('cap_percent')) * 100, 2), 'base': round(base, 3),
                         'pro': round(num(h.get('prorated_bonus')) + num(h.get('option_bonus')), 3), 'gtd': round(num(h.get('guaranteed_salary')), 3),
                         'dead': round(dead, 3), 'save': round(save, 3), 'dj1': round(dead_now_j1, 3), 'dj1n': round(dead_next_j1, 3), 'sj1': round(save_j1, 3)})
        if out is None and y > season and gtd_left <= 0.001 and (save > 0 or save_j1 > 0):
            out = {'y': y, 'june1': save <= 0}
    return out_rows, out


def slugify(s):
    s = re.sub(r"[^a-z0-9]+", '-', str(s).lower().replace("'", '')).strip('-')
    return s or 'player'


def main(season):
    players = pd.read_csv(get('players.csv', f'{REL}/players/players.csv'), low_memory=False)
    ids = pd.read_csv(get('db_playerids.csv', 'https://raw.githubusercontent.com/dynastyprocess/data/master/files/db_playerids.csv'), low_memory=False)
    roster = pd.read_csv(get(f'roster_{season}.csv', f'{REL}/weekly_rosters/roster_weekly_{season}.csv'), low_memory=False)

    fd = {k: v for k, v in zip(ids.gsis_id, ids.fantasy_data_id) if isinstance(k, str) and pd.notna(v)}
    espn = {k: int(float(v)) for k, v in zip(ids.gsis_id, ids.espn_id) if isinstance(k, str) and pd.notna(v) and str(v).replace('.', '', 1).isdigit()}   # for player news
    fd.update({k: v for k, v in zip(roster.gsis_id, roster.fantasy_data_id) if isinstance(k, str) and pd.notna(v)})

    def pid(gsis):   # same rule as update.py's player_id()
        if gsis in fd:
            return int(fd[gsis])
        digits = re.sub(r'\D', '', str(gsis))
        return 90000000 + int(digits[-7:] or 0)

    # ---------- season totals ----------
    seasons = {}
    for y in range(FIRST, season + 1):
        try:
            df = pd.read_csv(get(f'stats_player_reg_{y}.csv', f'{REL}/stats_player/stats_player_reg_{y}.csv', fresh=(y == season)), low_memory=False)
        except Exception as e:
            print('no season file', y, str(e)[:80]); continue
        for r in df.itertuples(index=False):
            g = getattr(r, 'player_id', None)
            pos = str(getattr(r, 'position', '') or '')
            if not isinstance(g, str) or (pos not in POS and pos != 'PK'):
                continue
            tm = str(getattr(r, 'recent_team', '') or '')
            s = {'y': y, 'tm': TEAM_FIX.get(tm, tm), 'pos': 'K' if pos == 'PK' else pos, 'g': int(num(r.games))}
            vals = {
                'cmp': r.completions, 'att': r.attempts, 'pyd': r.passing_yards, 'ptd': r.passing_tds, 'int': r.passing_interceptions,
                'car': r.carries, 'ryd': r.rushing_yards, 'rtd': r.rushing_tds,
                'tgt': r.targets, 'rec': r.receptions, 'reyd': r.receiving_yards, 'retd': r.receiving_tds,
                'fl': num(r.rushing_fumbles_lost) + num(r.receiving_fumbles_lost) + num(r.sack_fumbles_lost),
                'p2': r.passing_2pt_conversions, 'r2': r.rushing_2pt_conversions, 're2': r.receiving_2pt_conversions,
                'sttd': r.special_teams_tds, 'frtd': getattr(r, 'fumble_recovery_tds', 0),
                'fgm': getattr(r, 'fg_made', 0), 'fga': getattr(r, 'fg_att', 0), 'fglong': getattr(r, 'fg_long', 0),
                'xpm': getattr(r, 'pat_made', 0), 'xpa': getattr(r, 'pat_att', 0),
            }
            for k, v in vals.items():
                v = num(v)
                if v:
                    s[k] = int(v) if float(v).is_integer() else round(v, 1)
            ml = getattr(r, 'fg_made_list', '')
            if isinstance(ml, str) and ml.strip():
                s['fgl'] = [int(x) for x in re.findall(r'\d+', ml)]   # each made field goal's distance (kicker scoring)
            seasons.setdefault(g, []).append(s)

    keep = {g for g, ss in seasons.items() if any(s['y'] >= SITE_FROM for s in ss)}

    # ---------- contracts (OverTheCap via nflverse) ----------
    contracts = {}
    try:
        c = pd.read_parquet(get('historical_contracts.parquet', f'{REL}/contracts/historical_contracts.parquet', fresh=True))
        c = c[c['is_active'] == True] if 'is_active' in c.columns else c
        c = c.sort_values('year_signed')
        for r in c.itertuples(index=False):
            g = getattr(r, 'gsis_id', None)
            if not isinstance(g, str) or g not in keep:
                continue
            contracts[g] = {k: (round(float(getattr(r, k)), 3) if k in ('value', 'apy', 'guaranteed') else int(num(getattr(r, k))))
                            for k in ('year_signed', 'years', 'value', 'apy', 'guaranteed') if pd.notna(getattr(r, k, None))}
            contracts[g]['team'] = TEAM_FIX.get(str(getattr(r, 'team', '') or ''), str(getattr(r, 'team', '') or ''))
            # Year by year from this season on (see contract_years): cap hit, dead money and cap savings for a release
            # before each season and for a June 1 release, and the first year a release saves cap room ("potential out").
            hist = getattr(r, 'season_history', None)
            try:
                hist = [h for h in list(hist) if str(h.get('year', '')).isdigit()]
            except Exception:
                hist = []
            yrs, out = contract_years(hist, season)
            if yrs:
                contracts[g]['by_year'] = yrs
                contracts[g]['season'] = int(season)
                if out:
                    contracts[g]['out'] = out['y']
                    if out['june1']:
                        contracts[g]['out_j1'] = 1   # the out only works as a June 1 release
    except Exception as e:
        print('contracts skipped:', str(e)[:160])

    # ---------- bio ----------
    out = {}
    slugs = {}
    pl = players.set_index('gsis_id')
    for g in sorted(keep):
        b = pl.loc[g] if g in pl.index else None
        if isinstance(b, pd.DataFrame):
            b = b.iloc[0]
        ss = sorted(seasons[g], key=lambda s: s['y'])
        name = (str(b['display_name']) if b is not None and pd.notna(b['display_name']) else None) or g
        p = {'gsis': g, 'name': name, 'pos': ss[-1]['pos'], 'team': ss[-1]['tm'], 'seasons': ss}
        if b is not None:
            for k_out, k_in in (('birth', 'birth_date'), ('college', 'college_name'), ('jersey', 'jersey_number'), ('headshot', 'headshot'),
                                ('status', 'status'), ('draft_team', 'draft_team'), ('latest_team', 'latest_team')):
                v = b.get(k_in)
                if pd.notna(v) and str(v) != '':
                    p[k_out] = str(v)
            for k_out, k_in in (('height', 'height'), ('weight', 'weight'), ('draft_year', 'draft_year'), ('draft_round', 'draft_round'),
                                ('draft_pick', 'draft_pick'), ('exp', 'years_of_experience'), ('rookie', 'rookie_season'), ('last', 'last_season')):
                v = num(b.get(k_in), None)
                if v is not None:
                    p[k_out] = int(v)
            if p.get('latest_team'):
                p['team'] = TEAM_FIX.get(p['latest_team'], p['latest_team'])
        if g in contracts:
            p['contract'] = contracts[g]
        if g in espn:
            p['espn'] = espn[g]
        base = slugify(name)
        slug = base if base not in slugs else f'{base}-{pid(g)}'
        slugs[slug] = g
        p['slug'] = slug
        out[str(pid(g))] = p

    # ---------- depth charts (latest per team; offense + kicker) ----------
    depth = {}
    try:
        dc = pd.read_csv(get(f'depth_charts_{season}.csv', f'{REL}/depth_charts/depth_charts_{season}.csv', fresh=True), low_memory=False,
                         usecols=['dt', 'team', 'player_name', 'gsis_id', 'pos_grp', 'pos_abb', 'pos_rank'])
        latest = dc.groupby('team')['dt'].transform('max')
        dc = dc[(dc['dt'] == latest) & dc['pos_abb'].isin(['QB', 'RB', 'FB', 'WR', 'TE', 'PK'])]
        dc = dc[~dc['pos_grp'].str.contains('Defense| D$', regex=True, na=False)]
        for (tm, pos), grp in dc.groupby(['team', 'pos_abb']):
            tm = TEAM_FIX.get(tm, tm)
            seen, lst = set(), []
            for r in grp.sort_values('pos_rank').itertuples(index=False):
                if r.gsis_id in seen:
                    continue
                seen.add(r.gsis_id)
                key = str(pid(r.gsis_id)) if isinstance(r.gsis_id, str) else ''
                lst.append([key if key in out else '', r.player_name])
            depth.setdefault(tm, {})['K' if pos == 'PK' else pos] = lst
    except Exception as e:
        print('depth charts skipped:', str(e)[:160])

    data = {'updated': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'season': season,
            'contracts_source': 'OverTheCap via nflverse', 'players': out, 'depth': depth}
    raw = json.dumps(data, separators=(',', ':'), sort_keys=True).encode()
    body = json.dumps({k: v for k, v in data.items() if k != 'updated'}, separators=(',', ':'), sort_keys=True).encode()
    sha = hashlib.sha1(body).hexdigest()[:16]   # changes only when the content changes
    old = json.load(open(META)) if os.path.exists(META) else {}
    if old.get('sha') != sha:
        with gzip.open(OUT, 'wb', compresslevel=9) as f:
            f.write(raw)
        json.dump({'sha': sha, 'updated': data['updated'], 'players': len(out), 'teams': len(depth)}, open(META, 'w'))
    print(f'players: {len(out)} players, {len(contracts)} contracts, {len(depth)} depth charts, '
          f'{os.path.getsize(OUT) // 1024} KB' + ('' if old.get('sha') != sha else ' (unchanged)'))


if __name__ == '__main__':
    main(int(sys.argv[1]) if len(sys.argv) > 1 else datetime.date.today().year if datetime.date.today().month >= 3 else datetime.date.today().year - 1)
