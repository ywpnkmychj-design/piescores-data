"""Pie Scores daily updater.

Downloads the latest free nflverse NFL data, converts every finished game of the
current season into SportsDataIO BoxScoreV3 format (what the Pie Scores plugin reads),
and writes games/<season>/<game_id>.json.gz plus manifest.json.
The Pie Scores WordPress plugin reads manifest.json and imports games it doesn't have.

Usage: python update.py [SEASON]
"""
import json, sys, math, re, os, gzip, hashlib, datetime, urllib.request
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, 'cache')
TEMPLATE = json.load(open(os.path.join(HERE, 'template.json')))
REL = 'https://github.com/nflverse/nflverse-data/releases/download'

def download(season):
    os.makedirs(D, exist_ok=True)
    files = {
        f'stats_player_week_{season}.csv': f'{REL}/stats_player/stats_player_week_{season}.csv',
        f'stats_team_week_{season}.csv': f'{REL}/stats_team/stats_team_week_{season}.csv',
        f'pbp_{season}.csv.gz': f'{REL}/pbp/play_by_play_{season}.csv.gz',
        f'snaps_{season}.csv': f'{REL}/snap_counts/snap_counts_{season}.csv',
        f'roster_{season}.csv': f'{REL}/weekly_rosters/roster_weekly_{season}.csv',
        'players.csv': f'{REL}/players/players.csv',
        'db_playerids.csv': 'https://raw.githubusercontent.com/dynastyprocess/data/master/files/db_playerids.csv',
        'games.csv': 'https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv',
    }
    for name, url in files.items():
        print('downloading', name, flush=True)
        urllib.request.urlretrieve(url, os.path.join(D, name))

# SportsDataIO team keys / IDs (from fhop_thefhop_nfl_team)
TEAM_ID = {'ARI':1,'ATL':2,'BAL':3,'BUF':4,'CAR':5,'CHI':6,'CIN':7,'CLE':8,'DAL':9,'DEN':10,'DET':11,'GB':12,
           'HOU':13,'IND':14,'JAX':15,'KC':16,'MIA':19,'MIN':20,'NE':21,'NO':22,'NYG':23,'NYJ':24,'LV':25,
           'PHI':26,'PIT':28,'LAC':29,'SEA':30,'SF':31,'LAR':32,'TB':33,'TEN':34,'WAS':35}
NICK = {'ARI':'Cardinals','ATL':'Falcons','BAL':'Ravens','BUF':'Bills','CAR':'Panthers','CHI':'Bears','CIN':'Bengals',
        'CLE':'Browns','DAL':'Cowboys','DEN':'Broncos','DET':'Lions','GB':'Packers','HOU':'Texans','IND':'Colts',
        'JAX':'Jaguars','KC':'Chiefs','MIA':'Dolphins','MIN':'Vikings','NE':'Patriots','NO':'Saints','NYG':'Giants',
        'NYJ':'Jets','LV':'Raiders','PHI':'Eagles','PIT':'Steelers','LAC':'Chargers','SEA':'Seahawks','SF':'49ers',
        'LAR':'Rams','TB':'Buccaneers','TEN':'Titans','WAS':'Commanders'}
# SportsDataIO fantasy-defense PlayerIDs are not derivable; use stable synthetic ones per team
def tk(t):  # nflverse -> SportsDataIO team key
    return {'LA':'LAR','STL':'LAR','SD':'LAC','OAK':'LV'}.get(t, t)

POST_WEEK = {'WC':1,'DIV':2,'CON':3,'SB':4}
DAYS = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']

def num(x, default=0):
    if x is None: return default
    try:
        if isinstance(x, (float, np.floating)) and math.isnan(x): return default
    except Exception: pass
    if isinstance(x, (np.integer,)): return int(x)
    if isinstance(x, (np.floating, float)):
        return int(x) if float(x).is_integer() else round(float(x), 2)
    return x

def blank_like(tmpl):
    out = {}
    for k, v in tmpl.items():
        if isinstance(v, bool): out[k] = False
        elif isinstance(v, (int, float)): out[k] = 0
        elif isinstance(v, list): out[k] = []
        else: out[k] = None
    return out

def pct(a, b, nd=1):
    return round(100.0 * a / b, nd) if b else 0

def passer_rating(att, cmp_, yds, td, ints):
    if not att: return 0
    c = lambda v: max(0, min(2.375, v))
    a = c((cmp_ / att - 0.3) * 5); b = c((yds / att - 3) * 0.25)
    cc = c(td / att * 20); d = c(2.375 - ints / att * 25)
    return round((a + b + cc + d) / 6 * 100, 2)

def mmss_to_sec(s):
    if not isinstance(s, str) or ':' not in s: return 0
    m, sec = s.split(':'); return int(m) * 60 + int(sec)

# ---------------- fantasy scoring (SportsDataIO conventions, validated on 2021 sample) -------------
def fantasy(p):
    base = (p['PassingYards'] / 25 + 4 * p['PassingTouchdowns'] +
            p['RushingYards'] / 10 + 6 * p['RushingTouchdowns'] +
            p['ReceivingYards'] / 10 + 6 * p['ReceivingTouchdowns'] +
            6 * (p['PuntReturnTouchdowns'] + p['KickReturnTouchdowns'] + p['FumbleReturnTouchdowns'] * 0) +
            2 * (p['TwoPointConversionPasses'] + p['TwoPointConversionRuns'] + p['TwoPointConversionReceptions']) -
            2 * p['FumblesLost'])
    kick = 0
    if p['FieldGoalsMade'] or p['ExtraPointsMade']:
        kick = 3 * (p['FieldGoalsMade'] - p['FieldGoalsMade50Plus']) + 5 * p['FieldGoalsMade50Plus'] + p['ExtraPointsMade']
    std = base - 2 * p['PassingInterceptions'] + kick
    ppr = std + p['Receptions']
    half_int = base - 1 * p['PassingInterceptions'] + kick
    yahoo = half_int + 0.5 * p['Receptions']
    dk = (base + p['Receptions'] - 1 * p['PassingInterceptions'] + p['FumblesLost'] + kick +
          (3 if p['PassingYards'] >= 300 else 0) + (3 if p['RushingYards'] >= 100 else 0) + (3 if p['ReceivingYards'] >= 100 else 0))
    idp = (p['SoloTackles'] + 0.5 * p['AssistedTackles'] + 2 * p['Sacks'] + 0.1 * p['SackYards'] +
           p['TacklesForLoss'] + p['QuarterbackHits'] + 3 * p['Interceptions'] +
           3 * p['FumblesForced'] + 3 * p['FumblesRecovered'] + p['PassesDefended'] + 6 * p['DefensiveTouchdowns'] +
           2 * p['Safeties'])
    if p['PositionCategory'] == 'DEF':
        std = ppr = idp; yahoo = dk = 0
    if p['Position'] == 'K':
        yahoo = 0
    r = lambda v: round(v, 2)
    p['FantasyPoints'] = r(std); p['FantasyPointsPPR'] = r(ppr)
    p['FantasyPointsYahoo'] = r(yahoo); p['FantasyPointsFanDuel'] = r(yahoo)
    p['FantasyPointsDraftKings'] = r(dk); p['FantasyPointsFantasyDraft'] = r(dk)

def dst_points(pa, sacks, ints, fr, tds, safeties, blocks):
    tier = 10 if pa == 0 else 7 if pa <= 6 else 4 if pa <= 13 else 1 if pa <= 20 else 0 if pa <= 27 else -1 if pa <= 34 else -4
    return tier + sacks + 2 * ints + 2 * fr + 6 * tds + 2 * safeties + 2 * blocks

OFF_POS = {'QB','RB','FB','WR','TE','C','G','T','OT','OG','OL','HB'}
DEF_POS = {'DE','DT','NT','DL','LB','ILB','OLB','MLB','CB','S','SS','FS','DB','SAF'}
def pos_cat(pos):
    if pos in OFF_POS: return 'OFF'
    if pos in DEF_POS: return 'DEF'
    if pos in ('K','P','LS'): return 'ST'
    return 'OFF'

# ---------------------------------------------------------------------------------------------------
def load(season):
    S = {}
    S['games'] = pd.read_csv(f'{D}/games.csv', low_memory=False).query('season == @season')
    S['pstats'] = pd.read_csv(f'{D}/stats_player_week_{season}.csv', low_memory=False)
    S['tstats'] = pd.read_csv(f'{D}/stats_team_week_{season}.csv', low_memory=False)
    S['pbp'] = pd.read_csv(f'{D}/pbp_{season}.csv.gz', low_memory=False)
    S['snaps'] = pd.read_csv(f'{D}/snaps_{season}.csv', low_memory=False)
    S['roster'] = pd.read_csv(f'{D}/roster_{season}.csv', low_memory=False)
    ids = pd.read_csv(f'{D}/db_playerids.csv', low_memory=False)
    pl = pd.read_csv(f'{D}/players.csv', low_memory=False)
    fd = dict(zip(ids.gsis_id, ids.fantasy_data_id))
    fd.update({k: v for k, v in zip(S['roster'].gsis_id, S['roster'].fantasy_data_id) if pd.notna(v)})
    S['fdid'] = {k: int(v) for k, v in fd.items() if isinstance(k, str) and pd.notna(v)}
    S['pfr2gsis'] = {k: v for k, v in zip(pl.pfr_id, pl.gsis_id) if isinstance(k, str) and isinstance(v, str)}
    S['pfr2gsis'].update({k: v for k, v in zip(ids.pfr_id, ids.gsis_id) if isinstance(k, str) and isinstance(v, str)})
    S['plinfo'] = pl.set_index('gsis_id')[['display_name','short_name','position']].to_dict('index')
    S['pbp_by'] = {k: v for k, v in S['pbp'].groupby('game_id')}
    return S

def player_id(S, gsis):
    if gsis in S['fdid']: return S['fdid'][gsis]
    digits = re.sub(r'\D', '', str(gsis))
    return 90000000 + int(digits[-7:] or 0)   # synthetic, outside SportsDataIO's ID range

def build_game(S, g, score_id, seq):
    season = int(g.season)
    st = 1 if g.game_type == 'REG' else 3
    week = int(g.week) if st == 1 else POST_WEEK[g.game_type]
    home, away = tk(g.home_team), tk(g.away_team)
    hid, aid = TEAM_ID[home], TEAM_ID[away]
    gamekey = f"{season}{st}{week:02d}{hid:02d}"
    dt = f"{g.gameday}T{g.gametime}:00"
    day = f"{g.gameday}T00:00:00"
    pbp = S['pbp_by'].get(g.game_id, S['pbp'].iloc[0:0])
    hs, as_ = int(g.home_score), int(g.away_score)

    # quarter scores
    q = {}
    for side, col in (('H', 'total_home_score'), ('A', 'total_away_score')):
        prev = 0
        for qt in (1, 2, 3, 4):
            sub = pbp[pbp.qtr <= qt]
            v = int(sub[col].max()) if len(sub) else prev
            q[(side, qt)] = v - prev; prev = v
        total = hs if side == 'H' else as_
        q[(side, 5)] = total - prev

    # ---- Score
    sc = blank_like(TEMPLATE['Score'])
    sc.update(GameKey=gamekey, SeasonType=st, Season=season, Week=week, Date=dt, AwayTeam=away, HomeTeam=home,
              AwayScore=as_, HomeScore=hs, PointSpread=num(-g.spread_line, None), OverUnder=num(g.total_line, None),
              Quarter='F' if not g.overtime else 'F/OT', QuarterDescription='Final' if not g.overtime else 'Final/OT',
              HasStarted=True, IsInProgress=False, IsOver=True, Has1stQuarterStarted=True, Has2ndQuarterStarted=True,
              Has3rdQuarterStarted=True, Has4thQuarterStarted=True, IsOvertime=bool(g.overtime), Canceled=False,
              Closed=True, Day=day, DateTime=dt, AwayTeamID=aid, HomeTeamID=hid, GlobalGameID=score_id,
              GlobalAwayTeamID=aid, GlobalHomeTeamID=hid, ScoreID=score_id, Status='Final' if not g.overtime else 'F/OT',
              AwayTeamMoneyLine=num(g.away_moneyline, None), HomeTeamMoneyLine=num(g.home_moneyline, None),
              PointSpreadAwayTeamMoneyLine=num(g.away_spread_odds, None), PointSpreadHomeTeamMoneyLine=num(g.home_spread_odds, None),
              OverPayout=num(g.over_odds, None), UnderPayout=num(g.under_odds, None), NeutralVenue=(g.location == 'Neutral'),
              LastUpdated=dt, DateTimeUTC=None, StadiumID=None)
    for qt in (1, 2, 3, 4):
        sc[f'AwayScoreQuarter{qt}'] = q[('A', qt)]; sc[f'HomeScoreQuarter{qt}'] = q[('H', qt)]
    sc['AwayScoreOvertime'] = q[('A', 5)]; sc['HomeScoreOvertime'] = q[('H', 5)]
    sc['StadiumDetails'] = {'StadiumID': None, 'Name': g.stadium, 'City': None, 'State': None, 'Country': None,
                            'Capacity': None, 'PlayingSurface': 'Grass' if str(g.surface) == 'grass' else 'Artificial',
                            'GeoLat': None, 'GeoLong': None,
                            'Type': {'outdoors':'Outdoor','dome':'Dome','closed':'RetractableDome','open':'RetractableDome'}.get(str(g.roof), None)}

    quarters = []
    for i, qt in enumerate((1, 2, 3, 4)):
        quarters.append({'QuarterID': score_id * 10 + qt, 'ScoreID': score_id, 'Number': qt, 'Name': str(qt),
                         'Description': ['1st','2nd','3rd','4th'][i], 'AwayTeamScore': q[('A', qt)],
                         'HomeTeamScore': q[('H', qt)], 'Updated': dt, 'Created': dt})
    if g.overtime:
        quarters.append({'QuarterID': score_id * 10 + 5, 'ScoreID': score_id, 'Number': 5, 'Name': 'OT',
                         'Description': 'Overtime', 'AwayTeamScore': q[('A', 5)], 'HomeTeamScore': q[('H', 5)],
                         'Updated': dt, 'Created': dt})

    surface = sc['StadiumDetails']['PlayingSurface']
    temp = num(g.temp, None); wind = num(g.wind, None)
    common = dict(GameKey=gamekey, SeasonType=st, Season=season, Week=week, Stadium=g.stadium, PlayingSurface=surface,
                  Temperature=temp, Humidity=None, WindSpeed=wind, IsGameOver=True, Day=day, DateTime=dt,
                  GlobalGameID=score_id, ScoreID=score_id)

    # ---- team-level aggregates from pbp
    def team_pbp(team_nv):
        o = pbp[pbp.posteam == team_nv]
        d = {}
        d['FirstDownsByRushing'] = int(o.first_down_rush.sum()); d['FirstDownsByPassing'] = int(o.first_down_pass.sum())
        d['FirstDownsByPenalty'] = int(o.first_down_penalty.sum())
        d['FirstDowns'] = d['FirstDownsByRushing'] + d['FirstDownsByPassing'] + d['FirstDownsByPenalty']
        d['ThirdDownConversions'] = int(o.third_down_converted.sum())
        d['ThirdDownAttempts'] = d['ThirdDownConversions'] + int(o.third_down_failed.sum())
        d['FourthDownConversions'] = int(o.fourth_down_converted.sum())
        d['FourthDownAttempts'] = d['FourthDownConversions'] + int(o.fourth_down_failed.sum())
        drives = o.drop_duplicates('fixed_drive')
        d['TimeOfPossessionSeconds_total'] = int(drives.drive_time_of_possession.map(mmss_to_sec).sum())
        rz = drives[drives.drive_inside20 == 1]
        d['RedZoneAttempts'] = len(rz); d['RedZoneConversions'] = int((rz.fixed_drive_result == 'Touchdown').sum())
        gtg_drives = o[o.goal_to_go == 1].drop_duplicates('fixed_drive')
        d['GoalToGoAttempts'] = len(gtg_drives)
        d['GoalToGoConversions'] = int((gtg_drives.fixed_drive_result == 'Touchdown').sum())
        k = pbp[(pbp.play_type == 'kickoff') & (pbp.posteam != team_nv) & pbp.posteam.notna()]
        d['Kickoffs'] = len(k); d['KickoffTouchbacks'] = int(k.touchback.sum())
        d['PassingDropbacks'] = int(o.qb_dropback.sum())
        return d

    tstats = S['tstats'][S['tstats'].game_id == g.game_id].set_index('team')
    teams_nv = [g.away_team, g.home_team]
    agg = {}
    for t in teams_nv:
        r = tstats.loc[t] if t in tstats.index else pd.Series(dtype=float)
        v = lambda c: num(r.get(c, 0)) if len(r) else 0
        a = team_pbp(t)
        sack_yds = abs(v('sack_yards_lost'))
        a.update(PassingAttempts=v('attempts'), PassingCompletions=v('completions'),
                 PassingYards=v('passing_yards') - sack_yds, PassingTouchdowns=v('passing_tds'),
                 PassingInterceptions=v('passing_interceptions'), RushingAttempts=v('carries'),
                 RushingYards=v('rushing_yards'), RushingTouchdowns=v('rushing_tds'), TimesSacked=v('sacks_suffered'),
                 TimesSackedYards=sack_yds, Fumbles=v('fumbles_total') or (v('rushing_fumbles') + v('receiving_fumbles') + v('sack_fumbles')),
                 FumblesLost=v('fumbles_lost_total') or (v('rushing_fumbles_lost') + v('receiving_fumbles_lost') + v('sack_fumbles_lost')),
                 Penalties=v('penalties'), PenaltyYards=v('penalty_yards'), Punts=v('pt_att'), PuntYards=v('pt_yards'),
                 QuarterbackHits=v('def_qb_hits'), TacklesForLoss=v('def_tackles_for_loss'), Sacks=v('def_sacks'),
                 SackYards=abs(v('def_sack_yards')), SoloTackles=v('def_tackles_solo'), AssistedTackles=v('def_tackle_assists'),
                 PassesDefended=v('def_pass_defended'), FumblesForced=v('def_fumbles_forced'),
                 FumblesRecovered=v('fumble_recovery_opp'), FumbleReturnYards=v('fumble_recovery_yards_opp'),
                 InterceptionReturns=v('def_interceptions'), InterceptionReturnYards=v('def_interception_yards'),
                 PuntReturns=v('punt_returns'), PuntReturnYards=v('punt_return_yards'), KickReturns=v('kickoff_returns'),
                 KickReturnYards=v('kickoff_return_yards'), FieldGoalAttempts=v('fg_att'), FieldGoalsMade=v('fg_made'),
                 FieldGoalsHadBlocked=v('fg_blocked'), ExtraPointKickingAttempts=v('pat_att'),
                 ExtraPointKickingConversions=v('pat_made'), ExtraPointsHadBlocked=v('pat_blocked'),
                 PuntsHadBlocked=v('pt_blocked'), PuntNetYards=v('pt_net_yards'),
                 Safeties=v('def_safeties'), BlockedKicks=v('def_punt_blocks') + v('def_pat_blocks') + v('def_fg_blocks'),
                 ExtraPointPassingAttempts=0, ExtraPointRushingAttempts=0,
                 ExtraPointPassingConversions=v('passing_2pt_conversions'), ExtraPointRushingConversions=v('rushing_2pt_conversions'))
        pt = pbp[(pbp.touchdown == 1) & (pbp.td_team == t)]
        a['Touchdowns'] = len(pt)
        a['OffensivePlays'] = a['PassingAttempts'] + a['RushingAttempts'] + a['TimesSacked']
        a['OffensiveYards'] = a['PassingYards'] + a['RushingYards']
        a['ReturnYards'] = a['PuntReturnYards'] + a['InterceptionReturnYards'] + a['FumbleReturnYards']
        a['Giveaways'] = a['PassingInterceptions'] + a['FumblesLost']
        a['DefensiveTDs'] = len(pt[pt.posteam != t])
        agg[t] = a

    team_games = []
    for t, o in ((g.away_team, g.home_team), (g.home_team, g.away_team)):
        A, B = agg[t], agg[o]
        T = tk(t); O = tk(o)
        tg = blank_like(TEMPLATE['TeamGames'][0])
        tg.update(common)
        is_home = (t == g.home_team)
        score, oscore = (hs, as_) if is_home else (as_, hs)
        side, oside = ('H', 'A') if is_home else ('A', 'H')
        tg.update(Date=dt, Team=T, Opponent=O, HomeOrAway='HOME' if is_home else 'AWAY', Score=score,
                  OpponentScore=oscore, TotalScore=hs + as_, OverUnder=num(g.total_line, None),
                  PointSpread=num(-g.spread_line if is_home else g.spread_line, None), TeamName=NICK[T],
                  DayOfWeek=DAYS[pd.Timestamp(g.gameday).weekday()], TeamGameID=score_id * 10 + (1 if is_home else 0),
                  TeamID=TEAM_ID[T], OpponentID=TEAM_ID[O], GlobalTeamID=TEAM_ID[T], GlobalOpponentID=TEAM_ID[O])
        for qt in (1, 2, 3, 4):
            tg[f'ScoreQuarter{qt}'] = q[(side, qt)]; tg[f'OpponentScoreQuarter{qt}'] = q[(oside, qt)]
        tg['ScoreOvertime'] = q[(side, 5)]; tg['OpponentScoreOvertime'] = q[(oside, 5)]
        for pref, X, Y in (('', A, B), ('Opponent', B, A)):
            secs = X['TimeOfPossessionSeconds_total']
            vals = dict(X)
            vals['Takeaways'] = Y['Giveaways']
            vals['TurnoverDifferential'] = vals['Takeaways'] - X['Giveaways']
            vals['TimeOfPossessionMinutes'] = secs // 60; vals['TimeOfPossessionSeconds'] = secs % 60
            vals['TimeOfPossession'] = f"{secs // 60}:{secs % 60:02d}"
            vals['RushingYardsPerAttempt'] = round(X['RushingYards'] / X['RushingAttempts'], 1) if X['RushingAttempts'] else 0
            vals['PassingYardsPerAttempt'] = round(X['PassingYards'] / X['PassingAttempts'], 1) if X['PassingAttempts'] else 0
            vals['PassingYardsPerCompletion'] = round(X['PassingYards'] / X['PassingCompletions'], 1) if X['PassingCompletions'] else 0
            vals['CompletionPercentage'] = pct(X['PassingCompletions'], X['PassingAttempts'])
            vals['PasserRating'] = passer_rating(X['PassingAttempts'], X['PassingCompletions'], X['PassingYards'], X['PassingTouchdowns'], X['PassingInterceptions'])
            vals['OffensiveYardsPerPlay'] = round(X['OffensiveYards'] / X['OffensivePlays'], 1) if X['OffensivePlays'] else 0
            vals['ThirdDownPercentage'] = pct(X['ThirdDownConversions'], X['ThirdDownAttempts'])
            vals['FourthDownPercentage'] = pct(X['FourthDownConversions'], X['FourthDownAttempts'])
            vals['RedZonePercentage'] = pct(X['RedZoneConversions'], X['RedZoneAttempts'])
            vals['GoalToGoPercentage'] = pct(X['GoalToGoConversions'], X['GoalToGoAttempts'])
            vals['PuntAverage'] = round(X['PuntYards'] / X['Punts'], 1) if X['Punts'] else 0
            vals['PuntNetAverage'] = round(X['PuntNetYards'] / X['Punts'], 1) if X['Punts'] else 0
            vals['QuarterbackHitsDifferential'] = X['QuarterbackHits'] - Y['QuarterbackHits']
            vals['TacklesForLossDifferential'] = X['TacklesForLoss'] - Y['TacklesForLoss']
            vals['QuarterbackSacksDifferential'] = X['Sacks'] - Y['Sacks']
            for k, val in vals.items():
                key = pref + k
                if key in tg and k not in ('RedZonePercentage','GoalToGoPercentage','QuarterbackHitsDifferential',
                                          'TacklesForLossDifferential','QuarterbackSacksDifferential') or (pref == '' and key in tg):
                    tg[key] = val
                elif pref == 'Opponent' and key in tg:
                    tg[key] = val
        team_games.append(tg)

    # ---- players
    ps = S['pstats'][S['pstats'].game_id == g.game_id]
    snaps = S['snaps'][S['snaps'].game_id == g.game_id].copy()
    snaps['gsis'] = snaps.pfr_player_id.map(S['pfr2gsis'])
    roster = S['roster']
    rw = roster[(roster.week == g.week)].drop_duplicates('gsis_id').set_index('gsis_id')
    team_snaps = {}
    for t in teams_nv:
        sn = snaps[snaps.team == t]
        tot = {}
        for kind in ('offense', 'defense', 'st'):
            x = sn[sn[f'{kind}_pct'] > 0]
            tot[kind] = int(round((x[f'{kind}_snaps'] / x[f'{kind}_pct']).median())) if len(x) else 0
            full = sn[sn[f'{kind}_pct'] >= 1.0]
            if len(full): tot[kind] = int(full[f'{kind}_snaps'].max())
        team_snaps[t] = tot

    # long plays & return TDs from pbp
    def mx(col_id, col_val, sub=None):
        sub = pbp if sub is None else sub
        x = sub[sub[col_id].notna()].groupby(col_id)[col_val].max()
        return x.to_dict()
    pass_long = mx('passer_player_id', 'passing_yards'); rush_long = mx('rusher_player_id', 'rushing_yards')
    rec_long = mx('receiver_player_id', 'receiving_yards')
    pr_long = mx('punt_returner_player_id', 'return_yards'); kr_long = mx('kickoff_returner_player_id', 'return_yards')
    tdp = pbp[(pbp.touchdown == 1) & pbp.td_player_id.notna()]
    pr_td = tdp[tdp.play_type == 'punt'].td_player_id.value_counts().to_dict()
    kr_td = tdp[tdp.play_type == 'kickoff'].td_player_id.value_counts().to_dict()
    fr_td = tdp[(tdp.fumble_lost == 1) & (tdp.td_team != tdp.posteam)].td_player_id.value_counts().to_dict()
    int_td = tdp[(tdp.interception == 1)].td_player_id.value_counts().to_dict()

    ptmpl = TEMPLATE['PlayerGames'][0]
    players = []; seen = set(); pg_ids = {}
    def mkplayer(gsis, team_nv, pos, name, srow):
        pos = {'T':'OT','HB':'RB','MLB':'ILB','SAF':'S'}.get(pos, pos)
        P = blank_like(ptmpl)
        P['ScoringDetails'] = []
        is_home = team_nv == g.home_team
        T = tk(team_nv); O = tk(g.away_team if is_home else g.home_team)
        pid = player_id(S, gsis)
        P.update(common)
        P.update(GameKey=gamekey, PlayerID=pid, GameDate=dt, Team=T, Opponent=O, HomeOrAway='HOME' if is_home else 'AWAY',
                 Name=name, ShortName=name, Position=pos, PositionCategory=pos_cat(pos), Activated=1, Played=1, Started=0,
                 FantasyPosition=pos if pos in ('QB','RB','WR','TE','K') else pos, TeamID=TEAM_ID[T], OpponentID=TEAM_ID[O],
                 GlobalTeamID=TEAM_ID[T], GlobalOpponentID=TEAM_ID[O], DeclaredInactive=False,
                 PlayerGameID=score_id * 1000 + len(players), SnapCountsConfirmed=True,
                 FanDuelPosition=None, DraftKingsPosition=None, YahooPosition=None)
        if gsis in rw.index:
            jn = rw.loc[gsis].jersey_number
            P['Number'] = int(jn) if pd.notna(jn) else None
        if srow is not None:
            s = lambda c: num(srow.get(c, 0))
            P.update(PassingAttempts=s('attempts'), PassingCompletions=s('completions'), PassingYards=s('passing_yards'),
                     PassingTouchdowns=s('passing_tds'), PassingInterceptions=s('passing_interceptions'),
                     PassingSacks=s('sacks_suffered'), PassingSackYards=abs(s('sack_yards_lost')),
                     RushingAttempts=s('carries'), RushingYards=s('rushing_yards'), RushingTouchdowns=s('rushing_tds'),
                     ReceivingTargets=s('targets'), Receptions=s('receptions'), ReceivingYards=s('receiving_yards'),
                     ReceivingTouchdowns=s('receiving_tds'),
                     Fumbles=s('fumbles_total') or (s('rushing_fumbles') + s('receiving_fumbles') + s('sack_fumbles')),
                     FumblesLost=s('fumbles_lost_total') or (s('rushing_fumbles_lost') + s('receiving_fumbles_lost') + s('sack_fumbles_lost')),
                     FumblesOwnRecoveries=s('fumble_recovery_own'), FumblesOutOfBounds=s('fumbles_out_of_bounds'),
                     PuntReturns=s('punt_returns'), PuntReturnYards=s('punt_return_yards'),
                     KickReturns=s('kickoff_returns'), KickReturnYards=s('kickoff_return_yards'),
                     SoloTackles=s('def_tackles_solo'), AssistedTackles=s('def_tackle_assists'),
                     TacklesForLoss=s('def_tackles_for_loss'), Sacks=s('def_sacks'), SackYards=abs(s('def_sack_yards')),
                     QuarterbackHits=s('def_qb_hits'), PassesDefended=s('def_pass_defended'),
                     FumblesForced=s('def_fumbles_forced'), FumblesRecovered=s('fumble_recovery_opp'),
                     FumbleReturnYards=s('fumble_recovery_yards_opp'), Interceptions=s('def_interceptions'),
                     InterceptionReturnYards=s('def_interception_yards'), Safeties=s('def_safeties'),
                     BlockedKicks=s('def_punt_blocks') + s('def_pat_blocks') + s('def_fg_blocks'),
                     Punts=s('pt_att'), PuntYards=s('pt_yards'), PuntLong=s('pt_long'), PuntInside20=s('pt_inside_20'),
                     PuntTouchbacks=s('pt_touchback'), PuntNetYards=s('pt_net_yards'), PuntsHadBlocked=s('pt_blocked'),
                     FieldGoalsAttempted=s('fg_att'), FieldGoalsMade=s('fg_made'), FieldGoalsLongestMade=s('fg_long'),
                     FieldGoalsHadBlocked=s('fg_blocked'), ExtraPointsMade=s('pat_made'), ExtraPointsAttempted=s('pat_att'),
                     ExtraPointsHadBlocked=s('pat_blocked'),
                     FieldGoalsMade0to19=s('fg_made_0_19'), FieldGoalsMade20to29=s('fg_made_20_29'),
                     FieldGoalsMade30to39=s('fg_made_30_39'), FieldGoalsMade40to49=s('fg_made_40_49'),
                     FieldGoalsMade50Plus=s('fg_made_50_59') + s('fg_made_60_'),
                     TwoPointConversionPasses=s('passing_2pt_conversions'), TwoPointConversionRuns=s('rushing_2pt_conversions'),
                     TwoPointConversionReceptions=s('receiving_2pt_conversions'))
        P['PuntReturnTouchdowns'] = int(pr_td.get(gsis, 0)); P['KickReturnTouchdowns'] = int(kr_td.get(gsis, 0))
        P['FumbleReturnTouchdowns'] = int(fr_td.get(gsis, 0)); P['InterceptionReturnTouchdowns'] = int(int_td.get(gsis, 0))
        P['DefensiveTouchdowns'] = P['FumbleReturnTouchdowns'] + P['InterceptionReturnTouchdowns']
        P['SpecialTeamsTouchdowns'] = P['PuntReturnTouchdowns'] + P['KickReturnTouchdowns']
        P['OffensiveTouchdowns'] = P['RushingTouchdowns'] + P['ReceivingTouchdowns']
        P['Touchdowns'] = P['OffensiveTouchdowns'] + P['DefensiveTouchdowns'] + P['SpecialTeamsTouchdowns']
        P['Tackles'] = P['SoloTackles'] + P['AssistedTackles']
        P['PassingLong'] = num(pass_long.get(gsis, 0)) if P['PassingAttempts'] else 0
        P['RushingLong'] = num(rush_long.get(gsis, 0)) if P['RushingAttempts'] else 0
        P['ReceivingLong'] = num(rec_long.get(gsis, 0)) if P['Receptions'] else 0
        P['PuntReturnLong'] = num(pr_long.get(gsis, 0)) if P['PuntReturns'] else 0
        P['KickReturnLong'] = num(kr_long.get(gsis, 0)) if P['KickReturns'] else 0
        a, c, y = P['PassingAttempts'], P['PassingCompletions'], P['PassingYards']
        P['PassingCompletionPercentage'] = pct(c, a); P['PassingYardsPerAttempt'] = round(y / a, 1) if a else 0
        P['PassingYardsPerCompletion'] = round(y / c, 1) if c else 0
        P['PassingRating'] = passer_rating(a, c, y, P['PassingTouchdowns'], P['PassingInterceptions'])
        P['RushingYardsPerAttempt'] = round(P['RushingYards'] / P['RushingAttempts'], 1) if P['RushingAttempts'] else 0
        P['ReceivingYardsPerReception'] = round(P['ReceivingYards'] / P['Receptions'], 1) if P['Receptions'] else 0
        P['ReceptionPercentage'] = pct(P['Receptions'], P['ReceivingTargets'])
        P['ReceivingYardsPerTarget'] = round(P['ReceivingYards'] / P['ReceivingTargets'], 1) if P['ReceivingTargets'] else 0
        P['PuntReturnYardsPerAttempt'] = round(P['PuntReturnYards'] / P['PuntReturns'], 1) if P['PuntReturns'] else 0
        P['KickReturnYardsPerAttempt'] = round(P['KickReturnYards'] / P['KickReturns'], 1) if P['KickReturns'] else 0
        P['PuntAverage'] = round(P['PuntYards'] / P['Punts'], 1) if P['Punts'] else 0
        P['PuntNetAverage'] = round(P['PuntNetYards'] / P['Punts'], 1) if P['Punts'] else 0
        P['FieldGoalPercentage'] = pct(P['FieldGoalsMade'], P['FieldGoalsAttempted'])
        sn = snaps[snaps.gsis == gsis]
        ts = team_snaps.get(team_nv, {})
        P['OffensiveTeamSnaps'] = ts.get('offense', 0); P['DefensiveTeamSnaps'] = ts.get('defense', 0)
        P['SpecialTeamsTeamSnaps'] = ts.get('st', 0)
        if len(sn):
            r0 = sn.iloc[0]
            P['OffensiveSnapsPlayed'] = num(r0.offense_snaps); P['DefensiveSnapsPlayed'] = num(r0.defense_snaps)
            P['SpecialTeamsSnapsPlayed'] = num(r0.st_snaps)
        fantasy(P)
        pg_ids[gsis] = P['PlayerGameID']
        players.append(P)

    for _, r in ps.iterrows():
        if not isinstance(r.player_id, str) or not isinstance(r.player_display_name, str): continue
        info = S['plinfo'].get(r.player_id, {})
        pos = r.position if isinstance(r.position, str) else info.get('position', '')
        mkplayer(r.player_id, r.team, pos, r.player_display_name, r)
        seen.add(r.player_id)
    for _, r in snaps.iterrows():
        gs = r.gsis
        if not isinstance(gs, str) or gs in seen: continue
        if (r.offense_snaps or 0) + (r.defense_snaps or 0) + (r.st_snaps or 0) == 0: continue
        mkplayer(gs, r.team, r.position, r.player, None); seen.add(gs)
    players.sort(key=lambda P: -P['FantasyPointsPPR'])

    # ---- scoring plays & details
    scoring_plays, details = [], []
    sp = pbp[(pbp.touchdown == 1) | (pbp.field_goal_attempt == 1) | (pbp.safety == 1)]
    dseq = 0
    for i, (idx, r) in enumerate(sp.iterrows(), start=1):
        nxt = pbp.loc[idx:].iloc[1:2]
        h, a = int(r.total_home_score), int(r.total_away_score)
        if r.touchdown == 1 and len(nxt) and (nxt.iloc[0].extra_point_attempt == 1 or nxt.iloc[0].two_point_attempt == 1):
            h, a = int(nxt.iloc[0].total_home_score), int(nxt.iloc[0].total_away_score)
        team = r.td_team if r.touchdown == 1 else (r.posteam if r.field_goal_attempt == 1 else
               (g.home_team if r.posteam == g.away_team else g.away_team))
        spid = score_id * 100 + i
        desc = re.sub(r'^\(\d*:\d+\)\s*(\([^)]*\)\s*)*', '', str(r.desc)).replace('SAFETY', 'Safety')
        if r.safety == 1 and 'Safety' not in desc: desc += ' Safety'
        clock = r.time
        if len(nxt) and nxt.iloc[0].qtr == r.qtr and isinstance(nxt.iloc[0].time, str): clock = nxt.iloc[0].time
        clock = re.sub(r'^0(\d:)', r'\1', str(clock))
        scoring_plays.append({'GameKey': gamekey, 'SeasonType': st, 'ScoringPlayID': spid, 'Season': season, 'Week': week,
                              'AwayTeam': away, 'HomeTeam': home, 'Date': dt, 'Sequence': i, 'Team': tk(team),
                              'Quarter': str(int(r.qtr)) if r.qtr <= 4 else 'OT', 'TimeRemaining': clock,
                              'PlayDescription': desc, 'AwayScore': a, 'HomeScore': h, 'ScoreID': score_id})
        items = []
        if r.touchdown == 1:
            if r.pass_touchdown == 1:
                items += [(r.passer_player_id, 'PassingTouchdown', r.posteam), (r.receiver_player_id, 'ReceivingTouchdown', r.posteam)]
            elif r.rush_touchdown == 1:
                items.append((r.rusher_player_id, 'RushingTouchdown', r.posteam))
            elif r.field_goal_attempt == 1 and r.td_team != r.posteam:   # blocked or missed field goal returned for a TD
                items.append((r.td_player_id, 'BlockedFieldGoalReturnTouchdown' if r.field_goal_result == 'blocked' else 'FieldGoalReturnTouchdown', r.td_team))
                items.append((r.kicker_player_id, 'FieldGoalMissed', r.posteam, num(r.kick_distance, 0)))   # the kick itself still counts as a miss
            elif r.play_type == 'punt':
                items.append((r.td_player_id, 'BlockedPuntReturnTouchdown' if getattr(r, 'punt_blocked', 0) == 1 else 'PuntReturnTouchdown', r.td_team))
            elif r.play_type == 'kickoff':
                items.append((r.td_player_id, 'KickoffReturnTouchdown', r.td_team))
            elif r.interception == 1:
                items.append((r.td_player_id, 'InterceptionReturnTouchdown', r.td_team))
            elif r.fumble == 1:
                items.append((r.td_player_id, 'FumbleReturnTouchdown', r.td_team))
            else:
                items.append((r.td_player_id, 'Touchdown', r.td_team))
        elif r.field_goal_attempt == 1:
            items.append((r.kicker_player_id, 'FieldGoalMade' if r.field_goal_result == 'made' else 'FieldGoalMissed', r.posteam))
        elif r.safety == 1:
            items.append((r.safety_player_id, 'Safety', team))
        if r.touchdown == 1 and (r.play_type in ('kickoff', 'punt') or r.td_team != r.posteam):
            # return touchdowns (also blocked / missed field goals): the return distance, from the play text when it says it
            m = re.findall(r'for (-?\d+) yards?, TOUCHDOWN', str(r.desc))
            length = int(m[-1]) if m else num(r.return_yards, 0)
        elif r.field_goal_attempt == 1:
            length = num(r.kick_distance, 0)
        else:
            length = num(r.yards_gained, 0)
        for it in items:
            gs, typ, tm = it[0], it[1], it[2]
            it_len = it[3] if len(it) > 3 else length
            if not isinstance(tm, str): tm = team
            dseq += 1
            det = {'GameKey': gamekey, 'SeasonType': st, 'PlayerID': player_id(S, gs) if isinstance(gs, str) else None, 'Team': tk(tm), 'Season': season,
                   'Week': week, 'ScoringType': typ, 'Length': it_len, 'ScoringDetailID': score_id * 100 + dseq,
                   'PlayerGameID': pg_ids.get(gs), 'ScoringPlayID': spid}
            details.append(det)
            for P in players:
                if P['PlayerGameID'] == det['PlayerGameID']: P['ScoringDetails'].append(det)

    # ---- fantasy defense
    fdg = []
    ftmpl = TEMPLATE['FantasyDefenseGames'][0]
    for t, o in ((g.away_team, g.home_team), (g.home_team, g.away_team)):
        A, B = agg[t], agg[o]
        T, O = tk(t), tk(o)
        is_home = t == g.home_team
        pa = as_ if is_home else hs
        dtd = len(pbp[(pbp.touchdown == 1) & (pbp.td_team == t) & (pbp.posteam != t) & (pbp.play_type != 'kickoff') & (pbp.play_type != 'punt')])
        sttd = len(pbp[(pbp.touchdown == 1) & (pbp.td_team == t) & pbp.play_type.isin(['kickoff', 'punt'])])
        opp_players = [P for P in players if P['Team'] == O]
        F = blank_like(ftmpl); F['ScoringDetails'] = []
        F.update(common)
        F.update(Date=dt, Team=T, Opponent=O, PointsAllowed=pa, TouchdownsScored=dtd + sttd, SoloTackles=A['SoloTackles'],
                 AssistedTackles=A['AssistedTackles'], Sacks=A['Sacks'], SackYards=A['SackYards'],
                 PassesDefended=A['PassesDefended'], FumblesForced=A['FumblesForced'], FumblesRecovered=A['FumblesRecovered'],
                 FumbleReturnYards=A['FumbleReturnYards'], Interceptions=A['InterceptionReturns'],
                 InterceptionReturnYards=A['InterceptionReturnYards'], Safeties=A['Safeties'], BlockedKicks=A['BlockedKicks'],
                 PuntReturns=A['PuntReturns'], PuntReturnYards=A['PuntReturnYards'], KickReturns=A['KickReturns'],
                 KickReturnYards=A['KickReturnYards'], QuarterbackHits=A['QuarterbackHits'], TacklesForLoss=A['TacklesForLoss'],
                 DefensiveTouchdowns=dtd, SpecialTeamsTouchdowns=sttd, PointsAllowedByDefenseSpecialTeams=pa,
                 OffensiveYardsAllowed=B['OffensiveYards'], ThirdDownAttempts=B['ThirdDownAttempts'],
                 ThirdDownConversions=B['ThirdDownConversions'], FourthDownAttempts=B['FourthDownAttempts'],
                 FourthDownConversions=B['FourthDownConversions'], HomeOrAway='HOME' if is_home else 'AWAY',
                 PlayerID=TEAM_ID[T] * 1000 + 999, TeamID=TEAM_ID[T], OpponentID=TEAM_ID[O], GlobalTeamID=TEAM_ID[T],
                 GlobalOpponentID=TEAM_ID[O], FantasyDefenseID=score_id * 10 + (1 if is_home else 0))
        fp = dst_points(pa, A['Sacks'], A['InterceptionReturns'], A['FumblesRecovered'], dtd + sttd, A['Safeties'], A['BlockedKicks'])
        for k in ('FantasyPoints','FantasyPointsYahoo','FantasyPointsDraftKings','FantasyPointsFanDuel','FantasyPointsFantasyDraft'):
            F[k] = fp
        for posk, key in (('QB','Quarterback'),('RB','Runningback'),('WR','WideReceiver'),('TE','TightEnd'),('K','Kicker')):
            pts = round(sum(P['FantasyPoints'] for P in opp_players if P['Position'] == posk), 2)
            F[f'{key}FantasyPointsAllowed'] = pts
        F['FantasyPointsAllowed'] = round(sum(P['FantasyPoints'] for P in opp_players if P['PositionCategory'] != 'DEF'), 2)
        fdg.append(F)

    data = {'Score': sc, 'Quarters': quarters, 'TeamGames': team_games, 'PlayerGames': players,
            'FantasyDefenseGames': fdg, 'ScoringPlays': scoring_plays, 'ScoringDetails': details}
    season_str = f"{season}{'REG' if st == 1 else 'POST'}"
    return {'team': home, 'season': season_str, 'week': week if st == 1 else int(g.week), 'score_id': score_id, 'data': data}

def stable_score_id(season, game_type, week, home):
    # Unique and stable even if the NFL moves a game's date/time. Range never overlaps
    # SportsDataIO IDs (~17000-19500) or the one-time 2023-2026 import (69000-72999).
    wk = int(week)  # nflverse weeks: 1-18 regular season, 19-22 playoffs
    return 100000 + (season - 2000) * 10000 + wk * 100 + TEAM_ID[tk(home)]

def game_complete(S, g):
    """Only publish a game once nflverse has full stats for it."""
    if pd.isna(g.result): return False
    if not (S['pstats'].game_id == g.game_id).any(): return False
    pbp = S['pbp_by'].get(g.game_id)
    if pbp is None or not len(pbp): return False
    last = pbp.iloc[-1]
    return int(last.total_home_score) == int(g.home_score) and int(last.total_away_score) == int(g.away_score)

def scoring_list(row):
    """Scoring plays with the scorer's name, for the single-play clip search."""
    d = row['data']
    names = {p['PlayerID']: p['Name'] for p in d['PlayerGames']}
    out = []
    for sd in d.get('ScoringDetails') or []:
        t = sd.get('ScoringType', '')
        if t.endswith('Touchdown') and t != 'PassingTouchdown':
            kind = 'touchdown'
        else:
            continue   # touchdowns only: no field goal clips
        how = {'RushingTouchdown': 'run', 'ReceivingTouchdown': 'catch'}.get(t, 'return')   # pass or run decides some clips
        out.append({'ScoringPlayID': sd['ScoringPlayID'], 'name': names.get(sd.get('PlayerID'), ''), 'kind': kind,
                    'length': sd.get('Length'), 'player': sd.get('PlayerID'), 'how': how})
    return out

def main():
    today = datetime.date.today()
    season = int(sys.argv[1]) if len(sys.argv) > 1 else (today.year if today.month >= 3 else today.year - 1)
    download(season)
    S = load(season)
    games = S['games'].sort_values(['week', 'gameday', 'gametime', 'game_id'])
    outdir = os.path.join(HERE, 'games', str(season))
    os.makedirs(outdir, exist_ok=True)
    manifest_path = os.path.join(HERE, 'manifest.json')
    manifest = json.load(open(manifest_path)) if os.path.exists(manifest_path) else {'games': []}
    entries = {e['game_id']: e for e in manifest['games']}
    sys.path.insert(0, HERE); import highlights
    finder = highlights.Finder()
    n = 0
    for _, g in games.iterrows():
        if not game_complete(S, g): continue
        sid = stable_score_id(season, g.game_type, g.week, g.home_team)
        row = build_game(S, g, sid, n)
        try:   # official NFL YouTube highlights (video IDs only)
            hl = finder.game(g.game_id, row['data']['Score']['AwayTeam'], row['data']['Score']['HomeTeam'], int(g.week),
                             datetime.date.fromisoformat(str(g.gameday)[:10]), scoring_list(row))
            if hl:
                row['data']['Highlights'] = hl
        except Exception as e:
            print('highlights skipped for', g.game_id, str(e)[:120])
        raw = json.dumps(row, separators=(',', ':')).encode()
        rel = f'games/{season}/{g.game_id}.json.gz'
        with open(os.path.join(HERE, rel), 'wb') as fh:
            fh.write(gzip.compress(raw, mtime=0))
        sc = row['data']['Score']
        entries[g.game_id] = {'game_id': g.game_id, 'season': row['season'], 'week': int(row['week']),
                              'away': sc['AwayTeam'], 'home': sc['HomeTeam'], 'score_id': sid,
                              'file': rel, 'sha': hashlib.sha1(raw).hexdigest()[:12]}
        n += 1
    out = sorted(entries.values(), key=lambda e: (e['season'], e['week'], e['game_id']))
    if out != manifest['games']:   # only touch the file when something changed
        json.dump({'updated': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'), 'games': out},
                  open(manifest_path, 'w'), indent=0)
    finder.save()
    print(season, 'finished games published:', n)

if __name__ == '__main__':
    main()
