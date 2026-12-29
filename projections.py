"""Pie Scores weekly fantasy projections (Dec 2026).

For the next week's games, projects PPR fantasy points for each team's QB, RBs, WRs and TEs and writes
projections/<season>_<week>.json plus projections/current.json, which the Pie Scores plugin's
Projections page reads.

The model (tested on 2024-2026, about 6,350 player-games, see README):
  * each player's own average this season, half of it weighted toward recent games
  * blended 50/50 with what his targets and carries are usually worth at his position
  * early in the season, last season's average counts as about two extra games
  * scaled by Vegas: the team's expected points (from the spread and over/under) compared with what it
    usually scores, at 60% strength
  * defenses are only ever measured within the current season; they are shown for context, not used
    in the numbers (in testing they added nothing once the Vegas line was in)

A game's projections are frozen once it kicks off, so the saved files can be graded honestly later.

Usage: python projections.py [SEASON]
"""
import json, os, sys, datetime, urllib.request
import numpy as np
import pandas as pd
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, 'cache')
OUT = os.path.join(HERE, 'projections')
REL = 'https://github.com/nflverse/nflverse-data/releases/download'
POS = ['QB', 'RB', 'WR', 'TE']
ET = ZoneInfo('America/New_York')

# model settings (from the backtest)
P_DECAY = 0.85      # recency weight per week for the player's own average
W_RECENT = 0.5      # share of the own average that is recency-weighted
W_USAGE = 0.5       # share from targets / carries
K_PRIOR = 2.0       # last season's average counts as this many games
ALPHA = 0.6         # strength of the Vegas adjustment
TEAM_DECAY = 0.9    # recency weight for the team's usual points
MIN_PROJ = 0.5      # players below this are left out of the pie
QB_FILL_IN = 13.5   # PPR points for a starting QB with no games to go on (a typical fill-in starter)
QB_FILL_IN_STATS = {'py': 205, 'ry': 12, 'cy': 0, 'rec': 0, 'tgt': 0, 'car': 3, 'ptd': 1.2, 'rtd': 0.1, 'ctd': 0}
# stats projected alongside fantasy points (for the page's stat menu): key -> nflverse column
STATS = {'py': 'passing_yards', 'ry': 'rushing_yards', 'cy': 'receiving_yards', 'rec': 'receptions', 'tgt': 'targets',
         'car': 'carries', 'ptd': 'passing_tds', 'rtd': 'rushing_tds', 'ctd': 'receiving_tds'}


# home stadiums (for the weather forecast); neutral-site games get no forecast
STADIUM = {'ARI': (33.5276, -112.2626), 'ATL': (33.7554, -84.4008), 'BAL': (39.2780, -76.6227), 'BUF': (42.7738, -78.7870),
           'CAR': (35.2258, -80.8528), 'CHI': (41.8623, -87.6167), 'CIN': (39.0955, -84.5161), 'CLE': (41.5061, -81.6995),
           'DAL': (32.7473, -97.0945), 'DEN': (39.7439, -105.0201), 'DET': (42.3400, -83.0456), 'GB': (44.5013, -88.0622),
           'HOU': (29.6847, -95.4107), 'IND': (39.7601, -86.1639), 'JAX': (30.3239, -81.6373), 'KC': (39.0489, -94.4839),
           'LV': (36.0909, -115.1833), 'LAC': (33.9535, -118.3392), 'LA': (33.9535, -118.3392), 'MIA': (25.9580, -80.2389),
           'MIN': (44.9736, -93.2575), 'NE': (42.0909, -71.2643), 'NO': (29.9511, -90.0812), 'NYG': (40.8135, -74.0745),
           'NYJ': (40.8135, -74.0745), 'PHI': (39.9008, -75.1675), 'PIT': (40.4468, -80.0158), 'SF': (37.4030, -121.9700),
           'SEA': (47.5952, -122.3316), 'TB': (27.9759, -82.5033), 'TEN': (36.1665, -86.7713), 'WAS': (38.9077, -76.8645)}


# home stadiums with a roof. The schedule only says "open" or "closed" for a retractable roof after the game,
# so upcoming games there have no roof value; treat them as indoors (these roofs are closed in bad weather).
DOME = {'DET', 'MIN', 'NO', 'LV', 'LA', 'LAC'}
RETRACTABLE = {'ARI', 'ATL', 'DAL', 'HOU', 'IND'}


def weather(g):
    """Forecast at kickoff from Open-Meteo (free, no key). Indoors: just say so."""
    roof = g.roof if isinstance(g.roof, str) else ''
    neutral = getattr(g, 'location', '') == 'Neutral'
    if roof in ('dome', 'closed'):
        return {'indoor': True, 'text': 'Indoors'}
    if not roof and not neutral and g.home_team in DOME:
        return {'indoor': True, 'text': 'Indoors'}
    if roof != 'open' and not neutral and g.home_team in RETRACTABLE:
        return {'indoor': True, 'text': 'Indoors (retractable roof)'}
    if neutral or g.home_team not in STADIUM or g.ko is None:
        return None
    lat, lon = STADIUM[g.home_team]
    ko = g.ko.astimezone(datetime.timezone.utc)
    if ko - datetime.datetime.now(datetime.timezone.utc) > datetime.timedelta(days=15):
        return None
    day = ko.strftime('%Y-%m-%d')
    url = ('https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&hourly=temperature_2m,precipitation_probability,'
           'wind_speed_10m,wind_gusts_10m,snowfall&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=UTC&start_date=%s&end_date=%s'
           % (lat, lon, day, day))
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            h = json.load(r)['hourly']
        i = min(range(len(h['time'])), key=lambda j: abs(datetime.datetime.fromisoformat(h['time'][j]).replace(tzinfo=datetime.timezone.utc) - ko))
        w = {'temp': round(h['temperature_2m'][i]), 'wind': round(h['wind_speed_10m'][i]), 'gust': round(h['wind_gusts_10m'][i] or 0),
             'rain': int(h['precipitation_probability'][i] or 0), 'snow': float(h['snowfall'][i] or 0)}
    except Exception as e:
        print('  weather not available for', g.game_id, e)
        return None
    bits = ['%d\u00b0F' % w['temp'], 'wind %d mph' % w['wind'] + (' (gusts %d)' % w['gust'] if w['gust'] >= w['wind'] + 8 else '')]
    if w['snow'] > 0:
        bits.append('snow')
    elif w['rain'] >= 30:
        bits.append('%d%% chance of rain' % w['rain'])
    w['text'] = ', '.join(bits) + (' (retractable roof)' if roof in ('open', 'retractable') else '')
    w['retractable'] = roof in ('open', 'retractable')
    return w


SLEEPER_TEAM = {'LAR': 'LA', 'JAC': 'JAX', 'WSH': 'WAS', 'OAK': 'LV', 'SD': 'LAC'}
OUT_STATUS = {'Out', 'Doubtful', 'IR', 'PUP', 'Sus', 'NFI', 'COV', 'DNR'}


def norm_name(n):
    n = str(n or '').lower().replace('.', '').replace("'", '').replace('-', ' ')
    parts = [w for w in n.split() if w not in ('jr', 'sr', 'ii', 'iii', 'iv', 'v')]
    return ' '.join(parts)


def sleeper_status():
    """Injury status and depth chart for every NFL player from Sleeper's free public API.
    Sleeper asks apps to download the full list at most once a day, so a small copy is kept in projections/."""
    path = os.path.join(OUT, 'sleeper_players.json')
    fresh = os.path.exists(path) and (datetime.datetime.now().timestamp() - os.path.getmtime(path) < 20 * 3600)
    data = None
    if os.path.exists(path):
        try:
            data = json.load(open(path))
            fresh = fresh and (datetime.datetime.now(datetime.timezone.utc).timestamp() - data.get('t', 0) < 20 * 3600)
        except Exception:
            data, fresh = None, False
    if not fresh:
        try:
            print('downloading Sleeper player status', flush=True)
            with urllib.request.urlopen('https://api.sleeper.app/v1/players/nfl', timeout=60) as r:
                allp = json.load(r)
            keep = []
            for p in allp.values():
                if p.get('position') not in POS or not p.get('team'):
                    continue
                keep.append({'n': p.get('full_name') or ((p.get('first_name') or '') + ' ' + (p.get('last_name') or '')).strip(),
                             'tm': SLEEPER_TEAM.get(p['team'], p['team']), 'pos': p['position'], 'inj': p.get('injury_status'),
                             'dc': p.get('depth_chart_order'), 'g': p.get('gsis_id'),
                             'bp': p.get('injury_body_part'), 'pr': p.get('practice_participation')})
            data = {'t': datetime.datetime.now(datetime.timezone.utc).timestamp(), 'players': keep}
            json.dump(data, open(path, 'w'), separators=(',', ':'))
        except Exception as e:
            print('  Sleeper status not available:', e)
    return (data or {}).get('players', [])


def fetch(name, url):
    path = os.path.join(D, name)
    if not os.path.exists(path):
        try:
            print('downloading', name, flush=True)
            urllib.request.urlretrieve(url, path)
        except Exception as e:
            print('  could not download', name, e)
            return None
    return path


def season_now():
    t = datetime.date.today()
    return t.year if t.month >= 9 else t.year - 1


def read_stats(path):
    s = pd.read_csv(path, low_memory=False)
    s = s[s.position.isin(POS)].copy()
    for c in ['fantasy_points_ppr', 'targets', 'carries', 'receptions', 'rushing_yards', 'rushing_tds',
              'receiving_yards', 'receiving_tds', 'passing_yards', 'passing_tds', 'passing_interceptions', 'attempts']:
        if c not in s.columns:
            s[c] = 0
        s[c] = pd.to_numeric(s[c], errors='coerce').fillna(0)
    s['fp'] = s.fantasy_points_ppr
    s['tgt'] = s.targets
    s['car'] = s.carries
    return s


def kickoff(g):
    try:
        d = datetime.datetime.strptime(f'{g.gameday} {g.gametime}', '%Y-%m-%d %H:%M')
        return d.replace(tzinfo=ET)
    except Exception:
        return None


def main():
    season = int(sys.argv[1]) if len(sys.argv) > 1 else season_now()
    os.makedirs(D, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    games_csv = fetch('games.csv', 'https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv')
    cur_csv = fetch(f'stats_player_week_{season}.csv', f'{REL}/stats_player/stats_player_week_{season}.csv')
    prev_csv = fetch(f'stats_player_week_{season - 1}.csv', f'{REL}/stats_player/stats_player_week_{season - 1}.csv')
    roster_csv = fetch(f'roster_{season}.csv', f'{REL}/weekly_rosters/roster_weekly_{season}.csv')
    inj_csv = fetch(f'injuries_{season}.csv', f'{REL}/injuries/injuries_{season}.csv')
    if not games_csv:
        print('no schedule; stopping')
        return

    G = pd.read_csv(games_csv, low_memory=False)
    G = G[G.season == season].copy()
    if not len(G):
        print('no games for', season)
        return
    G['ko'] = [kickoff(g) for g in G.itertuples()]
    now = datetime.datetime.now(ET)
    upcoming = G[G.home_score.isna()]
    if not len(upcoming):
        print('season finished; nothing to project')
        return
    first = upcoming.sort_values(['gameday', 'gametime']).iloc[0]
    gtype, week = first.game_type, int(first.week)
    wk_games = G[(G.game_type == gtype) & (G.week == week)].copy()
    label = f'{season}_{week:02d}' if gtype == 'REG' else f'{season}_{gtype}'
    out_path = os.path.join(OUT, label + '.json')
    old = {}
    if os.path.exists(out_path):
        try:
            old = {g['id']: g for g in json.load(open(out_path)).get('games', [])}
        except Exception:
            old = {}

    s = read_stats(cur_csv) if cur_csv else pd.DataFrame(columns=['week'])
    # everything played so far this season (regular season, plus playoffs once they start)
    played_weeks = G[G.home_score.notna()]
    if len(s):
        s = s[(s.season_type == 'REG') | (gtype != 'REG')]
        # order games in time: regular season weeks first, then playoff rounds
        s['t'] = s.week + np.where(s.season_type == 'REG', 0, 100)
    W_T = week + (0 if gtype == 'REG' else 100)
    hist = s[s.t < W_T] if len(s) else s

    prior_avg = pd.Series(dtype=float)
    prior_stats = {k: pd.Series(dtype=float) for k in STATS}
    if prev_csv:
        pv = read_stats(prev_csv)
        pv = pv[pv.season_type == 'REG']
        a = pv.groupby('player_id').fp.agg(['mean', 'size'])
        prior_avg = a[a['size'] >= 4]['mean']
        keep = a[a['size'] >= 4].index
        prior_stats = {k: pv[pv.player_id.isin(keep)].groupby('player_id')[col].mean() for k, col in STATS.items()}

    # rosters and injuries
    roster = pd.DataFrame()
    if roster_csv:
        r = pd.read_csv(roster_csv, low_memory=False)
        r = r[r.position.isin(POS)]
        lw = r.week.max()
        roster = r[r.week == lw]
    out_ids = set()
    if inj_csv:
        try:
            ij = pd.read_csv(inj_csv, low_memory=False)
            ij = ij[(ij.week == week) & (ij.game_type == gtype)] if 'game_type' in ij.columns else ij[ij.week == week]
            out_ids = set(ij[ij.report_status.isin(['Out', 'Doubtful'])].gsis_id.dropna())
        except Exception as e:
            print('injury report not used:', e)
    inactive = set()
    if len(roster) and 'status' in roster.columns:
        inactive = set(roster[~roster.status.isin(['ACT'])].gsis_id.dropna())

    # Sleeper: injury status (Out / Doubtful / IR ...) and each team's depth chart, kept fresh daily
    SL = sleeper_status()
    sl_by_g = {p['g']: p for p in SL if p.get('g')}
    sl_by_n = {(norm_name(p['n']), p['tm']): p for p in SL}

    def sl_find(pid, name, team):
        p = sl_by_g.get(pid)
        if p is None and name:
            p = sl_by_n.get((norm_name(name), team))
        return p

    # usage value: PPR points per target / carry, by position (this season)
    coef = {}
    for p in ['RB', 'WR', 'TE']:
        h = hist[hist.position == p] if len(hist) else pd.DataFrame()
        if len(h) > 50:
            coef[p] = np.linalg.lstsq(h[['tgt', 'car']].values, h.fp.values, rcond=None)[0]
        else:
            coef[p] = np.array({'RB': [1.6, 0.75], 'WR': [1.75, 0.6], 'TE': [1.6, 0.6]}[p])

    # player averages this season
    if len(hist):
        wt = P_DECAY ** (hist.t.max() - hist.t)
        ws = wt.groupby(hist.player_id).sum()
        avg = hist.groupby('player_id').fp.mean()
        n = hist.groupby('player_id').fp.size()
        rfp = (hist.fp * wt).groupby(hist.player_id).sum() / ws
        rt = (hist.tgt * wt).groupby(hist.player_id).sum() / ws
        rc = (hist.car * wt).groupby(hist.player_id).sum() / ws
        # yards and touches per game, for the stat menu (same blend as fantasy points: half recent-weighted)
        SB = {}
        for k, col in STATS.items():
            plain = hist.groupby('player_id')[col].mean()
            recent = (hist[col] * wt).groupby(hist.player_id).sum() / ws
            SB[k] = W_RECENT * recent + (1 - W_RECENT) * plain
        last_team = hist.sort_values('t').groupby('player_id').team.last()
        names = hist.groupby('player_id').player_display_name.last()
        poss = hist.groupby('player_id').position.last()
        # where a player's points come from (for the Run / Pass slider) and how many are catches (for scoring)
        comp = hist.groupby('player_id')[['rushing_yards', 'rushing_tds', 'receiving_yards', 'receiving_tds',
                                          'passing_yards', 'passing_tds', 'passing_interceptions', 'receptions']].sum()
        last_att = hist.sort_values('t').groupby('player_id').attempts.last()
        last_t = hist.groupby('player_id').t.max()
    else:
        avg = n = rfp = rt = rc = last_team = names = poss = last_att = last_t = pd.Series(dtype=float)
        SB = {k: pd.Series(dtype=float) for k in STATS}
        comp = pd.DataFrame()

    # team scoring so far (for the Vegas comparison)
    TG = []
    for g in played_weeks.itertuples():
        tt = g.week + (0 if g.game_type == 'REG' else 100)
        TG.append((g.home_team, tt, g.home_score))
        TG.append((g.away_team, tt, g.away_score))
    TG = pd.DataFrame(TG, columns=['team', 't', 'pts'])

    def team_avg_pts(team):
        x = TG[(TG.team == team) & (TG.t < W_T)]
        if not len(x):
            return None
        w = TEAM_DECAY ** (x.t.max() - x.t)
        return float((x.pts * w).sum() / w.sum())

    # defense context, this season only: PPR points allowed per game to each position, ranked
    # (season to date and the defense's last 4 games; rank 1 = allows the most)
    defense = {}
    lg = {}
    if len(hist):
        tot = hist.groupby(['t', 'team', 'opponent_team', 'position']).fp.sum().reset_index()
        teams = sorted(set(G.home_team) | set(G.away_team))
        dg = TG[TG.t < W_T]   # each team's games played (its defense's games)
        for key, last in (('', None), ('4', 4)):
            vals = {}
            for t in teams:
                ts = sorted(dg[dg.team == t].t.unique())
                if last:
                    ts = ts[-last:]
                if not ts:
                    continue
                x = tot[(tot.opponent_team == t) & (tot.t.isin(ts))].groupby('position').fp.sum()
                for p in POS:
                    vals.setdefault(p, {})[t] = round(float(x.get(p, 0)) / len(ts), 1)
            for p in POS:
                order = sorted(vals.get(p, {}), key=lambda t: -vals[p][t])
                for i, t in enumerate(order):
                    defense.setdefault(t, {}).setdefault(p, {})['pg' + key] = vals[p][t]
                    defense[t][p]['rank' + key] = i + 1
        lg = {p: round(float(np.mean([defense[t][p]['pg'] for t in defense if p in defense[t]])), 1) for p in POS}

    def team_players(team, implied):
        ap = team_avg_pts(team)
        mult = (implied / ap) ** ALPHA if (implied and ap and ap > 0) else 1.0
        cand = set(last_team[last_team == team].index) if len(last_team) else set()
        if len(roster):
            on = roster[roster.team == team]
            cand |= set(on.gsis_id.dropna())
            gone = set(roster[roster.team != team].gsis_id.dropna())
            cand -= gone   # traded or signed elsewhere since
        cand -= out_ids | inactive
        rows = []
        for pid in cand:
            pos = poss.get(pid) if pid in poss.index else None
            name = names.get(pid) if pid in names.index else None
            if (pos is None or name is None) and len(roster):
                rr = roster[roster.gsis_id == pid]
                if len(rr):
                    pos = pos or rr.position.iloc[0]
                    name = name or rr.full_name.iloc[0]
            if pos not in POS or not name:
                continue
            nn = int(n.get(pid, 0)) if len(n) else 0
            pa = prior_avg.get(pid, np.nan)
            if nn == 0 and np.isnan(pa):
                continue
            if nn:
                own = W_RECENT * rfp[pid] + (1 - W_RECENT) * avg[pid]
                if pos in coef:
                    xfp = coef[pos][0] * rt[pid] + coef[pos][1] * rc[pid]
                    base = W_USAGE * xfp + (1 - W_USAGE) * own
                else:
                    base = own
                if not np.isnan(pa):
                    base = (K_PRIOR * pa + nn * base) / (K_PRIOR + nn)
            else:
                base = pa
            proj = max(0.0, base * mult)
            # split of his points: rushing vs passing game, and catches (for half / standard scoring)
            run, recs_share = {'QB': 0.15, 'RB': 0.6, 'WR': 0.03, 'TE': 0.0}[pos], {'QB': 0, 'RB': 0.2, 'WR': 0.3, 'TE': 0.33}[pos]
            if len(comp) and pid in comp.index:
                c = comp.loc[pid]
                rush = 0.1 * c.rushing_yards + 6 * c.rushing_tds
                other = 0.1 * c.receiving_yards + 6 * c.receiving_tds + 0.04 * c.passing_yards + 4 * c.passing_tds - 2 * c.passing_interceptions + c.receptions
                tot_ = rush + other
                if tot_ > 1:
                    run = float(min(1, max(0, rush / tot_)))
                    recs_share = float(min(1, max(0, c.receptions / tot_)))
            st = {}
            for k in STATS:
                cur_v = float(SB[k].get(pid, np.nan)) if (nn and pid in SB[k].index) else np.nan
                pr_v = float(prior_stats[k].get(pid, np.nan)) if pid in prior_stats[k].index else np.nan
                if not np.isnan(cur_v) and not np.isnan(pr_v):
                    v = (K_PRIOR * pr_v + nn * cur_v) / (K_PRIOR + nn)
                elif not np.isnan(cur_v):
                    v = cur_v
                elif not np.isnan(pr_v):
                    v = pr_v
                else:
                    v = 0.0
                st[k] = round(max(0.0, v * mult), 2 if k.endswith('td') else 1)
            rows.append(dict(id=pid, name=name, pos=pos, proj=round(proj, 2), run=round(run, 3),
                             rec=round(proj * recs_share, 2), st=st, gp=nn, avg=round(float(avg.get(pid, 0)) if nn else 0, 2),
                             t=int(last_t.get(pid, 0)) if nn else 0, att=float(last_att.get(pid, 0)) if nn else 0))
        # Sleeper says Out / Doubtful / on IR: leave him out
        note = None
        rows = [r for r in rows if not ((sl_find(r['id'], r['name'], team) or {}).get('inj') in OUT_STATUS)]
        # the starting QB: Sleeper's depth chart first (QB1 who isn't out), else the one who threw most recently
        qb1 = next((p for p in SL if p['tm'] == team and p['pos'] == 'QB' and p.get('dc') == 1 and p.get('inj') not in OUT_STATUS), None)
        if qb1:
            mine = [r for r in rows if r['pos'] == 'QB' and (r['id'] == qb1.get('g') or norm_name(r['name']) == norm_name(qb1['n']))]
            if mine:
                rows = [r for r in rows if r['pos'] != 'QB' or r is mine[0]]
            else:
                # a starter with no games this season (and no full season last year): project him like a typical fill-in QB
                base = QB_FILL_IN
                rows = [r for r in rows if r['pos'] != 'QB']
                rows.append(dict(id=qb1.get('g') or ('sl_' + norm_name(qb1['n']).replace(' ', '_')), name=qb1['n'], pos='QB',
                                 proj=round(base * mult, 2), run=0.12, rec=0.0, gp=0, avg=0, t=0, att=0,
                                 st={k: round(v * mult, 2 if k.endswith('td') else 1) for k, v in QB_FILL_IN_STATS.items()}))
                note = '%s is expected to start at QB with no games this season yet, so he is projected like a typical fill-in starter.' % qb1['n']
        qbs = [r for r in rows if r['pos'] == 'QB']
        if len(qbs) > 1:
            qbs.sort(key=lambda r: (r['t'] if r['att'] >= 10 else -1, r['proj']), reverse=True)
            keep = qbs[0]['id']
            rows = [r for r in rows if r['pos'] != 'QB' or r['id'] == keep]
        rows = [r for r in rows if r['proj'] >= MIN_PROJ]
        for r in rows:
            r.pop('t', None)
            r.pop('att', None)
        rows.sort(key=lambda r: (POS.index(r['pos']), -r['proj']))
        return rows, (round(ap, 1) if ap else None), note

    NICK = {'ARI': 'Cardinals', 'ATL': 'Falcons', 'BAL': 'Ravens', 'BUF': 'Bills', 'CAR': 'Panthers', 'CHI': 'Bears', 'CIN': 'Bengals',
            'CLE': 'Browns', 'DAL': 'Cowboys', 'DEN': 'Broncos', 'DET': 'Lions', 'GB': 'Packers', 'HOU': 'Texans', 'IND': 'Colts',
            'JAX': 'Jaguars', 'KC': 'Chiefs', 'LV': 'Raiders', 'LAC': 'Chargers', 'LA': 'Rams', 'MIA': 'Dolphins', 'MIN': 'Vikings',
            'NE': 'Patriots', 'NO': 'Saints', 'NYG': 'Giants', 'NYJ': 'Jets', 'PHI': 'Eagles', 'PIT': 'Steelers', 'SF': '49ers',
            'SEA': 'Seahawks', 'TB': 'Buccaneers', 'TEN': 'Titans', 'WAS': 'Commanders'}

    def team_trends(team, active):
        """Big changes in how a team splits the work: each player's share over the team's last 4 games vs. its games before.
        RBs: share of the RB group's carries + targets. WRs/TEs: share of the team's targets."""
        if not len(hist):
            return []
        ts = sorted(TG[(TG.team == team) & (TG.t < W_T)].t.unique())
        if len(ts) < 7:
            return []
        last, early = set(ts[-4:]), set(ts[:-4])
        h = hist[hist.team == team]
        out = []
        nick = NICK.get(team, team)
        def shares(rows, num, den):
            d = den(rows)
            return (num(rows) / d) if d > 0 else None
        for pid in active:
            if pid not in poss.index:
                continue
            pos = poss[pid]
            mine = h[h.player_id == pid]
            if pos == 'RB':
                grp = h[h.position == 'RB']
                f = lambda rows, sub: float((sub.car + sub.tgt).sum())
                a = shares(None, lambda _: float((mine[mine.t.isin(last)].car + mine[mine.t.isin(last)].tgt).sum()), lambda _: float((grp[grp.t.isin(last)].car + grp[grp.t.isin(last)].tgt).sum()))
                b = shares(None, lambda _: float((mine[mine.t.isin(early)].car + mine[mine.t.isin(early)].tgt).sum()), lambda _: float((grp[grp.t.isin(early)].car + grp[grp.t.isin(early)].tgt).sum()))
                what, thr, floor = 'of the ' + nick + '\u2019 RB carries and targets', 0.15, 0.25
            elif pos in ('WR', 'TE'):
                a = shares(None, lambda _: float(mine[mine.t.isin(last)].tgt.sum()), lambda _: float(h[h.t.isin(last)].tgt.sum()))
                b = shares(None, lambda _: float(mine[mine.t.isin(early)].tgt.sum()), lambda _: float(h[h.t.isin(early)].tgt.sum()))
                what, thr, floor = 'of the ' + nick + '\u2019 targets', 0.08, 0.12
            else:
                continue
            if a is None or b is None:
                continue
            if abs(a - b) >= thr and max(a, b) >= floor:
                name = names.get(pid, pid)
                up = a > b
                played_early = len(mine[mine.t.isin(early)]) > 0
                txt = ('%s has had %d%% %s over the last 4 games, %s from %d%% before that.' % (name, round(a * 100), what, 'up' if up else 'down', round(b * 100))
                       if played_early else '%s has had %d%% %s over the last 4 games, after not playing for them earlier this season.' % (name, round(a * 100), what))
                out.append({'id': pid, 'name': name, 'pos': pos, 'last4': round(a * 100), 'before': round(b * 100), 'up': up, 't': txt})
        out.sort(key=lambda r: -abs(r['last4'] - r['before']))
        return out[:4]

    games = []
    for g in wk_games.sort_values(['gameday', 'gametime']).itertuples():
        gid = g.game_id
        if g.ko is not None and now >= g.ko and gid in old:
            games.append(old[gid])   # kicked off: keep what we projected before the game
            continue
        spread = float(g.spread_line) if pd.notna(g.spread_line) else None   # home team favored by this much
        total = float(g.total_line) if pd.notna(g.total_line) else None
        imp_h = imp_a = None
        if spread is not None and total is not None:
            imp_h = round(total / 2 + spread / 2, 1)
            imp_a = round(total / 2 - spread / 2, 1)
        flags = []
        wx = weather(g)
        hhmm = str(g.gametime or '')
        both_short = pd.notna(g.away_rest) and pd.notna(g.home_rest) and g.away_rest <= 5 and g.home_rest <= 5
        if hhmm >= '19:30' or g.weekday in ('Thursday', 'Monday'):
            flags.append({'k': 'prime', 't': 'Prime time' + (' on short rest for both teams' if both_short else '') +
                          ': in the last three seasons, teams fell 10+ points short of Vegas in 17% of night games, vs 11% of day games' +
                          (' (19% on short rest).' if both_short else '.')})
        for side, rest in (('away', g.away_rest), ('home', g.home_rest)):
            if pd.notna(rest) and rest <= 5 and not both_short:
                team = g.away_team if side == 'away' else g.home_team
                flags.append({'k': 'rest', 'team': team, 't': f'{team} on short rest ({int(rest)} days): teams fell 10+ points short of Vegas in 19% of these games, vs 12% otherwise.'})
        wind = wx.get('wind') if wx and not wx.get('indoor') else None
        if wind is not None and wind >= 15 and not wx.get('retractable'):
            flags.append({'k': 'wind', 't': f'Wind about {int(wind)} mph at kickoff: strong wind has leaned toward lower scoring (small sample).'})
        if spread is not None and abs(spread) >= 7.5:
            fav = g.home_team if spread > 0 else g.away_team
            flags.append({'k': 'fav', 'team': fav, 't': f'{fav} favored by {abs(spread):g}: big favorites have tended to beat their Vegas points slightly.'})
        hp, hap, hnote = team_players(g.home_team, imp_h)
        apl, aap, anote = team_players(g.away_team, imp_a)
        for t_, n_ in ((g.away_team, anote), (g.home_team, hnote)):
            if n_:
                flags.append({'k': 'qb', 'team': t_, 't': t_ + ': ' + n_})
        trends = {g.away_team: team_trends(g.away_team, [r['id'] for r in apl]), g.home_team: team_trends(g.home_team, [r['id'] for r in hp])}
        games.append({
            'id': gid, 'kickoff': g.ko.isoformat() if g.ko is not None else None,
            'weekday': g.weekday, 'away': g.away_team, 'home': g.home_team,
            'spread': spread, 'total': total, 'roof': g.roof if pd.notna(g.roof) else None,
            'stadium': g.stadium if pd.notna(g.stadium) else None, 'flags': flags, 'weather': wx,
            'teams': {
                g.away_team: {'implied': imp_a, 'usual': aap, 'players': apl},
                g.home_team: {'implied': imp_h, 'usual': hap, 'players': hp},
            },
            'defense': {g.away_team: defense.get(g.away_team, {}), g.home_team: defense.get(g.home_team, {})},
            'trends': trends,
        })

    data = {
        'season': season, 'week': week, 'type': gtype, 'label': label,
        'generated': now.isoformat(timespec='minutes'), 'scoring': 'PPR', 'league': lg,
        'games': games,
        'model': 'Player averages + targets/carries, last season early on, 60% Vegas adjustment. Defenses: this season only.',
    }
    json.dump(data, open(out_path, 'w'), separators=(',', ':'))
    json.dump(data, open(os.path.join(OUT, 'current.json'), 'w'), separators=(',', ':'))
    print('wrote', out_path, len(games), 'games')


if __name__ == '__main__':
    main()
