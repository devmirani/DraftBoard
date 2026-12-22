#!/usr/bin/env python3
"""Nightly updater for the Season Tracker (index.html).

Usage:
  python3 tools/nightly.py scores --dir RESULTS_DIR --score-date YYYYMMDD [--in index.html] [--out index.html]
  python3 tools/nightly.py full   --dir RESULTS_DIR --score-date YYYYMMDD --slate-date YYYYMMDD [...]

RESULTS_DIR holds ESPN responses saved by the Apify web-fetch tool (any filenames; each file's first
line is the fetch wrapper JSON that records the URL). Everything is idempotent: re-running with the
same files changes nothing. Prints a report; lines starting with NEED: list fetches still missing.
"""
import argparse, datetime, glob, json, os, re, sys, urllib.parse
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
HERE = os.path.dirname(os.path.abspath(__file__))
NHLMAP = {'TB': 'TBL', 'NJ': 'NJD', 'SJ': 'SJS', 'LA': 'LAK', 'UTAH': 'UTA'}
NBAMAP = {'SA': 'sas', 'NY': 'nyk', 'GS': 'gsw', 'UTAH': 'uta', 'NO': 'nop', 'WSH': 'was'}
NBASCH = {'SA': 'SAS', 'NY': 'NYK', 'GS': 'GSW', 'UTAH': 'UTA', 'NO': 'NOP', 'WSH': 'WAS'}
REPORT = []


def say(*a):
    msg = ' '.join(str(x) for x in a)
    REPORT.append(msg)
    print(msg)


# ----------------------------------------------------------------------------- loading ESPN files
def read_wrapper(f):
    try:
        with open(f, encoding='utf-8', errors='ignore') as fh:
            first = fh.readline()
    except Exception:
        return None
    first = first.strip()
    if not first or first[0] not in '{[':
        return None
    try:
        o = json.loads(first)
    except Exception:
        # older format: whole file is JSON
        try:
            o = json.load(open(f, encoding='utf-8'))
        except Exception:
            return None
    if isinstance(o, list) and o and isinstance(o[0], dict) and 'text' in o[0]:
        try:
            o = json.loads(o[0]['text'])
        except Exception:
            return None
    if isinstance(o, dict) and 'body' in o and 'path' in o:
        return o
    return None


def load_dir(d):
    out = {}
    for f in sorted(glob.glob(os.path.join(d, '**', '*'), recursive=True), key=lambda p: os.path.getmtime(p) if os.path.isfile(p) else 0):
        if not os.path.isfile(f):
            continue
        w = read_wrapper(f)
        if not w:
            continue
        q = urllib.parse.parse_qs(urllib.parse.urlparse(w['path']).query)
        if 'url' not in q:
            continue
        out[q['url'][0]] = w['body']
    return out


def box_of(b):
    i = b.find('"boxscore":')
    if i < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(b[i + 11:])[0]
    except Exception:
        return None


class Files:
    def __init__(self, d):
        self.raw = load_dir(d)
        self.sb = {}      # (sport, yyyymmdd) -> json
        self.nflweek = {}  # week -> raw text
        self.box = {}     # (sport, eventid) -> boxscore
        self.summ = {}    # (sport, eventid) -> raw text
        self.inj_nhl = None
        self.inj_nfl = None
        for url, b in self.raw.items():
            m = re.search(r'/(hockey/nhl|basketball/nba|football/nfl)/scoreboard\?(.*)$', url)
            if m:
                sport = {'hockey/nhl': 'nhl', 'basketball/nba': 'nba', 'football/nfl': 'nfl'}[m.group(1)]
                q = urllib.parse.parse_qs(m.group(2))
                if 'week' in q:
                    self.nflweek[int(q['week'][0])] = b
                else:
                    try:
                        self.sb[(sport, q['dates'][0])] = json.loads(b)
                    except Exception:
                        say('WARN: could not parse scoreboard', sport, q.get('dates'))
                continue
            m = re.search(r'/(hockey/nhl|basketball/nba|football/nfl)/summary\?event=(\d+)', url)
            if m:
                sport = {'hockey/nhl': 'nhl', 'basketball/nba': 'nba', 'football/nfl': 'nfl'}[m.group(1)]
                bx = box_of(b)
                if bx:
                    self.box[(sport, m.group(2))] = bx
                self.summ[(sport, m.group(2))] = b
                continue
            if 'espn.com/nhl/injuries' in url:
                self.inj_nhl = b
            elif 'espn.com/nfl/injuries' in url:
                self.inj_nfl = b


# ----------------------------------------------------------------------------- helpers
def jget(s, name):
    k = s.index('const %s = ' % name) + len('const %s = ' % name)
    obj, end = json.JSONDecoder().raw_decode(s[k:])
    return obj, k, k + end


def jset(s, name, obj):
    _, k, e = jget(s, name)
    return s[:k] + json.dumps(obj, separators=(',', ':'), ensure_ascii=False) + s[e:]


def date_label(ymd):
    d = datetime.datetime.strptime(ymd, '%Y%m%d')
    return d.strftime('%b ') + str(d.day)


def toi_sec(t):
    p = t.split(':')
    return int(p[0]) * 60 + int(p[1])


def et_dt(iso):
    return datetime.datetime.strptime(iso[:16], '%Y-%m-%dT%H:%M').replace(tzinfo=datetime.timezone.utc).astimezone(ET)


def tk(a):
    return 'WAS' if a == 'WSH' else a


def signed(v):
    return '%+d' % int(v)


MONTH = {m: i for i, m in enumerate(['Sep', 'Oct', 'Nov', 'Dec', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun'])}


def dkey(d):
    a = d.split()
    return (MONTH[a[0]], int(a[1]))


# ----------------------------------------------------------------------------- NHL / NBA game logs
def add_nhl(s, F, ymd):
    nhl, _, _ = jget(s, 'NHL_RAW')
    label = date_label(ymd)
    sbj = F.sb.get(('nhl', ymd))
    if not sbj:
        say('NEED: nhl scoreboard', ymd)
        return s
    added = 0
    for e in sbj['events']:
        st = e['status']['type']
        if st['name'] != 'STATUS_FINAL':
            continue
        c = e['competitions'][0]
        bx = F.box.get(('nhl', e['id']))
        if not bx:
            say('NEED: nhl summary', e['id'], e['shortName'])
            continue
        sc = {x['team']['abbreviation']: int(x['score']) for x in c['competitors']}
        det = st.get('shortDetail', '')
        x = 'OT' if 'OT' in det else ('SO' if 'SO' in det else '')
        info = []
        for t in bx['players']:
            pl, gk = [], []
            for g in t['statistics']:
                ks = g['keys']
                if g.get('name') == 'goalies':
                    for a in g['athletes']:
                        stt = dict(zip(ks, a['stats']))
                        if toi_sec(stt['timeOnIce']) > 0:
                            gk.append([a['athlete']['displayName'], int(stt['shotsAgainst']), int(stt['saves']), int(stt['goalsAgainst']), stt['timeOnIce']])
                else:
                    for a in g['athletes']:
                        stt = dict(zip(ks, a['stats']))
                        if toi_sec(stt['timeOnIce']) > 0:
                            pl.append([a['athlete']['displayName'], a['athlete']['position']['abbreviation'], int(stt['goals']), int(stt['assists']), int(stt['shotsTotal']), int(stt['plusMinus'].replace('+', '')), int(stt['hits']), stt['timeOnIce']])
            pl.sort(key=lambda r: r[0].split()[-1].lower())
            info.append(dict(ab=t['team']['abbreviation'], name=t['team']['displayName'], pl=pl, gk=gk))
        for i in (0, 1):
            me, op = info[i], info[1 - i]
            key = NHLMAP.get(me['ab'], me['ab'])
            if key not in nhl:
                say('WARN: unknown NHL team', me['ab'])
                continue
            ms, os_ = sc[me['ab']], sc[op['ab']]
            scs = f'{ms}-{os_}' + (f' ({x})' if x else '')
            home = [q for q in c['competitors'] if q['team']['abbreviation'] == me['ab']][0]['homeAway'] == 'home'
            gm = {'d': label, 'o': ('vs. ' if home else 'at ') + op['name'], 'r': 'W' if ms > os_ else ('OTL' if x else 'L'), 's': scs, 'p': me['pl'], 'k': me['gk']}
            if any(g['d'] == gm['d'] and g['o'] == gm['o'] for g in nhl[key]):
                continue
            nhl[key].append(gm)
            added += 1
    say('NHL games added (team entries):', added)
    return jset(s, 'NHL_RAW', nhl) if added else s


def add_nba(s, F, ymd):
    nba, _, _ = jget(s, 'NBA_RAW')
    label = date_label(ymd)
    sbj = F.sb.get(('nba', ymd))
    if not sbj:
        say('NEED: nba scoreboard', ymd)
        return s
    added = 0
    for e in sbj['events']:
        if e['status']['type']['name'] != 'STATUS_FINAL':
            continue
        c = e['competitions'][0]
        bx = F.box.get(('nba', e['id']))
        if not bx:
            say('NEED: nba summary', e['id'], e['shortName'])
            continue
        SB = {x['team']['abbreviation']: (int(x['score']), x['homeAway']) for x in c['competitors']}
        info = []
        for t in bx['players']:
            g = t['statistics'][0]
            ks = g['keys']
            pl = []
            for a in g['athletes']:
                if a.get('didNotPlay') or not a['stats']:
                    continue
                st = dict(zip(ks, a['stats']))
                if st['minutes'] in ('-', '--', ''):
                    continue
                tpm = int(st['threePointFieldGoalsMade-threePointFieldGoalsAttempted'].split('-')[0])
                ftm, fta = [int(v) for v in st['freeThrowsMade-freeThrowsAttempted'].split('-')]
                pl.append([a['athlete']['displayName'], int(st['minutes']), int(st['points']), int(st['rebounds']), int(st['assists']), ftm, fta, int(st['steals']), int(st['blocks']), a['athlete'].get('position', {}).get('abbreviation', 'F'), tpm])
            info.append(dict(ab=t['team']['abbreviation'], name=t['team']['displayName'], pts=int(g['totals'][1]), pl=pl))
        for i in (0, 1):
            me, op = info[i], info[1 - i]
            if SB[me['ab']][0] != me['pts']:
                say('WARN: NBA score mismatch', e['shortName'], me['ab'], me['pts'], SB[me['ab']][0])
                continue
            key = NBAMAP.get(me['ab'], me['ab'].lower())
            if key not in nba:
                say('WARN: unknown NBA team', me['ab'])
                continue
            home = SB[me['ab']][1] == 'home'
            gm = {'d': label, 'o': ('vs. ' if home else 'at ') + op['name'], 'r': 'W' if me['pts'] > op['pts'] else 'L', 's': f"{me['pts']}-{op['pts']}", 'p': me['pl']}
            if any(g['d'] == gm['d'] and g['o'] == gm['o'] for g in nba[key]):
                continue
            nba[key].append(gm)
            added += 1
    say('NBA games added (team entries):', added)
    return jset(s, 'NBA_RAW', nba) if added else s


# ----------------------------------------------------------------------------- NFL
TL = re.compile(r'^(\s*\{ id:"(\w+)".*?abbr:"(\w+)".*?record:")([^"]*)(", upcoming:")([^"]*)(", games:)(\[.*\])( \},?)$')


def num(x):
    x = str(x).strip()
    if re.fullmatch(r'-?\d+', x):
        return int(x)
    try:
        return float(x)
    except Exception:
        return x


def build_team(t):
    G = {g['name']: g for g in t['statistics']}

    def rows(name, conv):
        g = G.get(name)
        out = []
        if not g:
            return out
        for a in g['athletes']:
            r = {'name': a['athlete']['displayName'], 'num': str(a['athlete'].get('jersey', ''))}
            r.update(conv(a['stats']))
            out.append(r)
        return out

    def tot(name):
        g = G.get(name)
        return g['totals'] if g and g['totals'] else None

    def ii(x):
        return int(float(x))
    box_ = {}
    P = G['passing']['totals']
    box_['passingTeam'] = {'cAtt': P[0], 'yds': ii(P[1]), 'avg': P[2], 'td': ii(P[3]), 'int': ii(P[4]), 'sacks': P[5], 'rtg': P[7]}
    R = G['rushing']['totals']
    box_['rushingTeam'] = {'car': ii(R[0]), 'yds': ii(R[1]), 'avg': R[2], 'td': ii(R[3]), 'long': ii(R[4])}
    V = G['receiving']['totals']
    box_['receivingTeam'] = {'rec': ii(V[0]), 'yds': ii(V[1]), 'avg': V[2], 'td': ii(V[3]), 'long': ii(V[4]), 'tgts': ii(V[5])}
    Dd = G['defensive']['totals']
    box_['defenseTeam'] = {'tot': ii(Dd[0]), 'solo': ii(Dd[1]), 'sacks': num(Dd[2]), 'tfl': num(Dd[3]), 'pd': ii(Dd[4]), 'qbhts': ii(Dd[5]), 'td': ii(Dd[6])}

    def rt(name):
        T = tot(name)
        if not T:
            return {'no': 0, 'yds': 0, 'avg': '0.0', 'long': 0, 'td': 0}
        return {'no': ii(T[0]), 'yds': ii(T[1]), 'avg': T[2], 'long': ii(T[3]), 'td': ii(T[4])}
    box_['kickReturnsTeam'] = rt('kickReturns')
    box_['puntReturnsTeam'] = rt('puntReturns')
    K = tot('kicking')
    box_['kickingTeam'] = {'fg': K[0], 'pct': K[1], 'long': ii(K[2]), 'xp': K[3], 'pts': ii(K[4])} if K else {'fg': '0/0', 'pct': '0.0', 'long': 0, 'xp': '0/0', 'pts': 0}
    U = tot('punting')
    box_['puntingTeam'] = {'no': ii(U[0]), 'yds': ii(U[1]), 'avg': U[2], 'tb': ii(U[3]), 'in20': ii(U[4]), 'long': ii(U[5])} if U else {'no': 0, 'yds': 0, 'avg': '0.0', 'tb': 0, 'in20': 0, 'long': 0}
    box_['passing'] = rows('passing', lambda a: {'cAtt': a[0], 'yds': ii(a[1]), 'avg': a[2], 'td': ii(a[3]), 'int': ii(a[4]), 'sacks': a[5], 'qbr': a[6], 'rtg': a[7]})
    box_['rushing'] = rows('rushing', lambda a: {'car': ii(a[0]), 'yds': ii(a[1]), 'avg': a[2], 'td': ii(a[3]), 'long': ii(a[4])})
    box_['receiving'] = rows('receiving', lambda a: {'rec': ii(a[0]), 'yds': ii(a[1]), 'avg': a[2], 'td': ii(a[3]), 'long': ii(a[4]), 'tgts': ii(a[5])})
    box_['defense'] = rows('defensive', lambda a: {'tot': ii(a[0]), 'solo': ii(a[1]), 'sacks': num(a[2]), 'tfl': num(a[3]), 'pd': ii(a[4]), 'qbhts': ii(a[5]), 'td': ii(a[6])})
    box_['interceptions'] = rows('interceptions', lambda a: {'int': ii(a[0]), 'yds': ii(a[1]), 'td': ii(a[2])})
    box_['kickReturns'] = rows('kickReturns', lambda a: {'no': ii(a[0]), 'yds': ii(a[1]), 'avg': a[2], 'long': ii(a[3]), 'td': ii(a[4])})
    box_['puntReturns'] = rows('puntReturns', lambda a: {'no': ii(a[0]), 'yds': ii(a[1]), 'avg': a[2], 'long': ii(a[3]), 'td': ii(a[4])})
    box_['kicking'] = rows('kicking', lambda a: {'fg': a[0], 'pct': a[1], 'long': ii(a[2]), 'xp': a[3], 'pts': ii(a[4])})
    box_['punting'] = rows('punting', lambda a: {'no': ii(a[0]), 'yds': ii(a[1]), 'avg': a[2], 'tb': ii(a[3]), 'in20': ii(a[4]), 'long': ii(a[5])})
    return box_


def newrec(old, res):
    rec = [int(x) for x in old.split('-')]
    while len(rec) < 3:
        rec.append(0)
    rec[{'W': 0, 'L': 1, 'T': 2}[res]] += 1
    return f'{rec[0]}-{rec[1]}' + (f'-{rec[2]}' if rec[2] else '')


def team_names(s):
    return {v: k for k, v in NFL_TEAMS_N.items()}


def sched():
    return json.load(open(os.path.join(HERE, 'nflsched.json')))


def upcoming_for(team, week, names, SCH):
    """text for the team's next game after `week`"""
    w = week + 1
    if str(w) not in SCH:
        return 'Season complete'
    for g in SCH[str(w)]:
        a, h = g[2].split(' @ ')
        a, h = tk(a), tk(h)
        if team in (a, h):
            d = et_dt(g[1])
            t = d.strftime('%a, ') + d.strftime('%I:%M %p').lstrip('0')
            opp = h if team == a else a
            return f'Week {w} {"at" if team == a else "vs."} {names.get(opp, opp)} \u2014 {t}'
    return f'Week {w} \u2014 Bye week'


def add_nfl(s, F, ymd):
    sbj = F.sb.get(('nfl', ymd))
    if not sbj:
        say('NFL: no scoreboard file for', ymd, '(fine if no NFL games that day)')
        return s
    names = team_names(s)
    SCH = sched()
    lines = s.split('\n')
    idx = {}
    for n, l in enumerate(lines):
        m = TL.match(l)
        if m:
            idx[m.group(3)] = n
    RZ = json.loads(re.search(r'const NFL_RZ = (\{.*?\});\n', s, re.S).group(1))
    added = 0
    for e in sbj['events']:
        if e['status']['type']['name'] != 'STATUS_FINAL':
            continue
        wk = e['week']['number']
        c = e['competitions'][0]
        bx = F.box.get(('nfl', e['id']))
        if not bx:
            say('NEED: nfl summary', e['id'], e['shortName'])
            continue
        S = {x['team']['abbreviation']: (int(x['score']), x['homeAway']) for x in c['competitors']}
        teams = bx['players']
        ab = [t['team']['abbreviation'] for t in teams]
        rzv = {}
        for tt in bx['teams']:
            for st in tt['statistics']:
                if st['name'] == 'redZoneAttempts':
                    rzv[tt['team']['abbreviation']] = st['displayValue']
        for i in (0, 1):
            me, op = teams[i], teams[1 - i]
            a = me['team']['abbreviation']
            oa = op['team']['abbreviation']
            t_ = tk(a)
            ms, os_ = S[a][0], S[oa][0]
            res = 'W' if ms > os_ else ('L' if ms < os_ else 'T')
            o = ('vs. ' if S[a][1] == 'home' else 'at ') + op['team']['displayName']
            gm = {'season': 2026, 'week': f'Week {wk}', 'opponent': o, 'result': res, 'score': f'{ms}-{os_}', 'box': build_team(me)}
            up = upcoming_for(t_, wk, names, SCH)
            if t_ in idx:
                n = idx[t_]
                m = TL.match(lines[n])
                games = json.loads(m.group(8))
                if any(g['week'] == f'Week {wk}' for g in games):
                    continue
                games.append(gm)
                nr = newrec(m.group(4), res)
                lines[n] = m.group(1) + nr + m.group(5) + up + m.group(7) + json.dumps(games, separators=(',', ':'), ensure_ascii=False) + m.group(9)
            else:
                ai = next((n for n, l in enumerate(lines) if l.strip() == f'abbr: "{t_}",'), None)
                if ai is None:
                    say('WARN: NFL team line not found', t_)
                    continue
                ri = next(n for n in range(ai, ai + 8) if lines[n].strip().startswith('record:'))
                ui, gi = ri + 1, ri + 2
                gl = lines[gi]
                gj = json.loads(gl[gl.find('['):gl.rfind(']') + 1])
                if any(g['week'] == f'Week {wk}' for g in gj):
                    continue
                gj.append(gm)
                old = re.search(r'"([^"]*)"', lines[ri]).group(1)
                lines[ri] = f'    record:"{newrec(old, res)}",'
                lines[ui] = f'    upcoming:"{up}",'
                lines[gi] = gl[:gl.find('[')] + json.dumps(gj, separators=(',', ':'), ensure_ascii=False) + gl[gl.rfind(']') + 1:]
            added += 1
        RZ['|'.join(sorted(ab)) + f'|{wk}'] = rzv
    say('NFL games added (team entries):', added)
    if not added:
        return s
    s = '\n'.join(lines)
    return re.sub(r'const NFL_RZ = \{.*?\};\n', lambda m_: 'const NFL_RZ = ' + json.dumps(RZ, separators=(',', ':'), ensure_ascii=False) + ';\n', s, count=1, flags=re.S)


# ----------------------------------------------------------------------------- schedules
def sched_rows(s, name):
    k = s.index('const %s = ' % name)
    obj, end = json.JSONDecoder().raw_decode(s[k + len('const %s = ' % name):])
    return obj, k + len('const %s = ' % name), k + len('const %s = ' % name) + end


def extend_schedules(s, F):
    for sport, name, mp in (('nhl', 'NHL_SCHEDULE', NHLMAP), ('nba', 'NBA_SCHEDULE', NBASCH)):
        rows, a, b = sched_rows(s, name)
        have = {r.split('|')[0] for r in rows}
        new = []
        for (sp, ymd), j in sorted(F.sb.items()):
            if sp != sport:
                continue
            evs = []
            for e in j['events']:
                d = et_dt(e['date'])
                comp = {x['homeAway']: x['team']['abbreviation'] for x in e['competitions'][0]['competitors']}
                evs.append((e['date'], f"{mp.get(comp['away'], comp['away'])}@{mp.get(comp['home'], comp['home'])} {d.strftime('%I:%M %p').lstrip('0')}"))
            if not evs:
                continue
            d0 = et_dt(sorted(evs)[0][0])
            day = d0.strftime('%a %b ') + str(d0.day)
            # use scoreboard date as the ET day (events after midnight belong to the same slate day)
            sd = datetime.datetime.strptime(ymd, '%Y%m%d')
            day = sd.strftime('%a %b ') + str(sd.day)
            if day in have:
                continue
            new.append(day + '|' + '|'.join(t for _, t in sorted(evs)))
            have.add(day)
        if new:
            rows = rows + new
            s = s[:a] + json.dumps(rows, ensure_ascii=False, indent=2).replace('\n', '\n') + s[b:]
            say(sport.upper(), 'schedule rows added:', len(new), '->', new[-1].split('|')[0])
    return s


# ----------------------------------------------------------------------------- NHL game breakdown
NHL_NAMES = {'Anaheim Ducks': 'ANA', 'Boston Bruins': 'BOS', 'Buffalo Sabres': 'BUF', 'Calgary Flames': 'CGY', 'Carolina Hurricanes': 'CAR', 'Chicago Blackhawks': 'CHI', 'Colorado Avalanche': 'COL', 'Columbus Blue Jackets': 'CBJ', 'Dallas Stars': 'DAL', 'Detroit Red Wings': 'DET', 'Edmonton Oilers': 'EDM', 'Florida Panthers': 'FLA', 'Los Angeles Kings': 'LAK', 'Minnesota Wild': 'MIN', 'Montreal Canadiens': 'MTL', 'Nashville Predators': 'NSH', 'New Jersey Devils': 'NJD', 'New York Islanders': 'NYI', 'New York Rangers': 'NYR', 'Ottawa Senators': 'OTT', 'Philadelphia Flyers': 'PHI', 'Pittsburgh Penguins': 'PIT', 'San Jose Sharks': 'SJS', 'Seattle Kraken': 'SEA', 'St. Louis Blues': 'STL', 'Tampa Bay Lightning': 'TBL', 'Toronto Maple Leafs': 'TOR', 'Utah Mammoth': 'UTA', 'Vancouver Canucks': 'VAN', 'Vegas Golden Knights': 'VGK', 'Washington Capitals': 'WSH', 'Winnipeg Jets': 'WPG'}


def parse_nhl_inj(md):
    inj = {}
    for m in re.finditer(r'\n([A-Z][A-Za-z. ]+)\n\n\| NAME[^\n]*\n\| ---[^\n]*\n((?:\|[^\n]*\n?)+)', md):
        t = NHL_NAMES.get(m.group(1).strip())
        if not t:
            continue
        rows = []
        for ln in m.group(2).strip().split('\n'):
            c = [x.strip() for x in ln.strip().strip('|').split('|')]
            if len(c) < 5:
                continue
            nm = re.sub(r'^\[([^\]]*)\].*$', r'\1', c[0])
            st = {'Injured Reserve': 'IR', 'Out': 'Out', 'Day-To-Day': 'DTD'}.get(c[3])
            if not st:
                continue
            cm = re.sub(r'^[A-Z][a-z]{2} \d+:\s*', '', c[4])[:170]
            rows.append([nm, c[1], st, c[2], cm])
        inj[t] = rows
    return inj


def nhl_gb(s, F, ymd):
    sbj = F.sb.get(('nhl', ymd))
    if not sbj or not sbj['events']:
        say('NHL GB: no scoreboard/games for slate date', ymd, '- left unchanged')
        if not sbj:
            say('NEED: nhl scoreboard', ymd)
        return s
    if not F.inj_nhl:
        say('NEED: nhl injuries markdown (https://www.espn.com/nhl/injuries, formats ["markdown"])')
    ab = lambda a: NHLMAP.get(a, a)
    games = []
    for e in sorted(sbj['events'], key=lambda e: e['date']):
        c = e['competitions'][0]
        if not c.get('odds'):
            continue
        o = c['odds'][0]
        comp = {x['homeAway']: x for x in c['competitors']}
        A, H = ab(comp['away']['team']['abbreviation']), ab(comp['home']['team']['abbreviation'])
        t = et_dt(e['date']).strftime('%I:%M %p').lstrip('0')
        n = lambda x: int(str(x).replace('+', ''))
        try:
            mlH, mlA = n(o['moneyline']['home']['close']['odds']), n(o['moneyline']['away']['close']['odds'])
            psH, psA = o['pointSpread']['home']['close'], o['pointSpread']['away']['close']
            fav = 'H' if psH['line'].startswith('-') else 'A'
            favO = n(psH['odds'] if fav == 'H' else psA['odds'])
            dogO = n(psA['odds'] if fav == 'H' else psH['odds'])
            tot = float(o['overUnder'])
            ov, un = n(o['total']['over']['close']['odds']), n(o['total']['under']['close']['odds'])
        except Exception:
            say('WARN: NHL odds incomplete for', e['shortName'])
            continue
        g = {}
        for side in ('away', 'home'):
            x = comp[side]
            a = A if side == 'away' else H
            pr = [p for p in (x.get('probables') or []) if p.get('name') == 'probableStartingGoalie']
            g[a] = [pr[0]['athlete']['displayName'], 'Confirmed' if pr[0].get('status', {}).get('type') == 'confirmed' else 'Unconfirmed'] if pr else ['TBD', 'Unconfirmed']
        games.append({'id': e['id'], 'away': A, 'home': H, 't': t, 'mlA': mlA, 'mlH': mlH, 'fav': fav, 'favOdds': favO, 'dogOdds': dogO, 'tot': tot, 'ov': ov, 'un': un, 'g': g})
    if not games:
        say('NHL GB: no games with odds yet; left unchanged')
        return s
    inj_all = parse_nhl_inj(F.inj_nhl) if F.inj_nhl else {}
    prev, _, _ = jget(s, 'NHLGB_DATA')
    need = {x for g in games for x in (g['away'], g['home'])}
    inj = {}
    for t in sorted(need):
        inj[t] = inj_all.get(t, prev.get('inj', {}).get(t, []) if not F.inj_nhl else [])
    sd = datetime.datetime.strptime(ymd, '%Y%m%d')
    now = datetime.datetime.now(ET)
    data = {'asof': now.strftime('%a %b ') + str(now.day) + ', ' + now.strftime('%I:%M %p').lstrip('0') + ' ET', 'days': [{'label': sd.strftime('%a %b ') + str(sd.day), 'games': games}], 'inj': inj}
    say('NHL GB:', data['days'][0]['label'], len(games), 'games; goalies confirmed:', sum(1 for g in games for v in g['g'].values() if v[1] == 'Confirmed'), 'of', 2 * len(games))
    return jset(s, 'NHLGB_DATA', data)


# ----------------------------------------------------------------------------- NFL injuries + game breakdown
NFL_TEAMS_N = {'Arizona Cardinals': 'ARI', 'Atlanta Falcons': 'ATL', 'Baltimore Ravens': 'BAL', 'Buffalo Bills': 'BUF', 'Carolina Panthers': 'CAR', 'Chicago Bears': 'CHI', 'Cincinnati Bengals': 'CIN', 'Cleveland Browns': 'CLE', 'Dallas Cowboys': 'DAL', 'Denver Broncos': 'DEN', 'Detroit Lions': 'DET', 'Green Bay Packers': 'GB', 'Houston Texans': 'HOU', 'Indianapolis Colts': 'IND', 'Jacksonville Jaguars': 'JAX', 'Kansas City Chiefs': 'KC', 'Las Vegas Raiders': 'LV', 'Los Angeles Chargers': 'LAC', 'Los Angeles Rams': 'LAR', 'Miami Dolphins': 'MIA', 'Minnesota Vikings': 'MIN', 'New England Patriots': 'NE', 'New Orleans Saints': 'NO', 'New York Giants': 'NYG', 'New York Jets': 'NYJ', 'Philadelphia Eagles': 'PHI', 'Pittsburgh Steelers': 'PIT', 'San Francisco 49ers': 'SF', 'Seattle Seahawks': 'SEA', 'Tampa Bay Buccaneers': 'TB', 'Tennessee Titans': 'TEN', 'Washington Commanders': 'WAS'}


def parse_nfl_inj(b):
    HDR = 'NAMEPOSEST. RETURN DATESTATUSCOMMENT'
    body = b[b.index('hidden') + 6:]
    parts = body.split(HDR)
    names = sorted(NFL_TEAMS_N, key=len, reverse=True)
    POS = 'ILB|OLB|MLB|EDGE|OT|OG|OL|DE|DT|DL|NT|LB|CB|DB|FS|SS|LS|FB|PK|QB|RB|WR|TE|G|C|T|S|K|P'
    ST = 'Out|Doubtful|Questionable|Injured Reserve|Day-To-Day|Physically Unable to Perform|Suspension|Non-Football Injury|Reserve/Retired|Inactive|Active'
    MON = 'Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec'
    pat = re.compile(r"((?:[A-Z][A-Za-z'’.\-]*?)(?: (?:[A-Z][A-Za-z'’.\-]*?))*?)(" + POS + r")((?:" + MON + r") \d{1,2})(" + ST + ")")
    out, order = {}, []
    for i in range(len(parts) - 1):
        tail = parts[i]
        t = None
        for n in names:
            if tail.endswith(n):
                t = n
                break
        order.append(t)
    for i, t in enumerate(order):
        if not t:
            continue
        blk = parts[i + 1]
        nxt = order[i + 1] if i + 1 < len(order) else None
        if nxt and blk.endswith(nxt):
            blk = blk[:-len(nxt)]
        ms = list(pat.finditer(blk))
        rows = []
        for k, m in enumerate(ms):
            end = ms[k + 1].start() if k + 1 < len(ms) else len(blk)
            nm = re.sub(r'^.*?[a-z]{3,}\.(?=[A-Z])', '', m.group(1))
            pos = m.group(2)
            if re.search(r' I+$', nm) and pos == 'ILB':
                nm += 'I'
                pos = 'LB'
            rows.append([nm, pos, m.group(4), m.group(3), blk[m.end():end].strip()])
        out[NFL_TEAMS_N[t]] = rows
    return out


SM = {'Out': 'OUT', 'Doubtful': 'DOUBT', 'Questionable': 'Q', 'Injured Reserve': 'IR'}


def nfl_injuries(s, F, ymd):
    if not F.inj_nfl:
        say('NEED: nfl injuries text (https://www.espn.com/nfl/injuries, formats ["text"])')
        return s, None
    new = parse_nfl_inj(F.inj_nfl)
    if len(new) < 30 or sum(len(v) for v in new.values()) < 300:
        say('WARN: NFL injuries parse looks incomplete (teams %d) - skipped' % len(new))
        return s, None
    i = s.index('const INJURIES = [')
    j = s.index('\n];', i)
    oldrows = re.findall(r'\["(\w+)", "([^"]*)", "(\w+)", "([^"]*)", "(\w+)"\]', s[i:j])
    oldinj = {(r[0], r[1]): r[3] for r in oldrows}

    def inj_type(c):
        m = re.search(r'\(([A-Za-z][A-Za-z /\-]{2,28})\)', c)
        if not m:
            return ''
        t = m.group(1).strip()
        return t[:1].upper() + t[1:]
    lines = []
    for t in sorted(new):
        for r in new[t]:
            st = SM.get(r[2])
            if not st:
                continue
            it = inj_type(r[4]) or oldinj.get((t, r[0]), '')
            lines.append(' ["%s", "%s", "%s", "%s", "%s"]' % (t, r[0].replace('"', '\\"'), r[1], it, st))
    s = s[:i] + 'const INJURIES = [\n' + ',\n'.join(lines) + s[j:]
    d = datetime.datetime.strptime(ymd, '%Y%m%d')
    lab = d.strftime('%b ') + str(d.day)
    s = re.sub(r'Injury report \\u00b7 [A-Z][a-z]{2} \d+', lambda m: 'Injury report \\u00b7 ' + lab, s, count=1)
    s = re.sub(r'Source: ESPN NFL injuries page \([^)]*\)\.', 'Source: ESPN NFL injuries page (%s).' % (d.strftime('%a %b ') + str(d.day)), s, count=1)
    say('NFL injuries rows:', len(lines))
    return s, new


def event_segments(body):
    parts = re.split(r'(?="id":"\d{9}","uid":"s:\d+~l:\d+~e:\d+","date")', body)[1:]
    return parts


def seg_lines(p):
    det = re.search(r'"details":"([^"]*)"', p)
    ou = re.search(r'"overUnder":([\d.]+)', p)
    ml = re.search(r'"moneyline":\{.*?"home":\{"close":\{"odds":"([+-]?\d+)".*?"away":\{"close":\{"odds":"([+-]?\d+)"', p[:40000], re.S)
    if not (det and ou and ml):
        return None
    m = re.match(r'(\w+) ([+-]?[\d.]+)', det.group(1))
    if not m:
        return None
    return {'fav': tk(m.group(1)), 'sp': float(m.group(2)), 'tot': float(ou.group(1)), 'mlH': signed(ml.group(1)), 'mlA': signed(ml.group(2))}


def summary_lines(F, eid):
    b = F.summ.get(('nfl', eid))
    if not b or '"pickcenter":' not in b:
        return None
    try:
        pc = json.JSONDecoder().raw_decode(b[b.index('"pickcenter":') + len('"pickcenter":'):])[0][0]
        m = re.match(r'(\w+) ([+-]?[\d.]+)', pc['details'])
        return {'fav': tk(m.group(1)), 'sp': float(m.group(2)), 'tot': float(pc['overUnder']), 'mlH': signed(pc['homeTeamOdds']['moneyLine']), 'mlA': signed(pc['awayTeamOdds']['moneyLine'])}
    except Exception:
        return None


def nfl_gb(s, F, inj_new, ymd):
    g, _, _ = jget(s, 'GB_DATA')
    wk = g['week']
    body = F.nflweek.get(wk)
    if not body:
        say('NEED: nfl week scoreboard (https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates=2026&seasontype=2&week=%d)' % wk)
        return s
    segs = {re.match(r'"id":"(\d+)"', p).group(1): p for p in event_segments(body)}
    gm = {x['id']: x for x in g['games']}
    final_ids = set()
    upd, missing = 0, []
    for eid, x in list(gm.items()):
        p = segs.get(eid)
        if p is not None and re.search(r'"name":"STATUS_FINAL"', p[:6000]):
            final_ids.add(eid)
            continue
        L = seg_lines(p) if p is not None else None
        if not L:
            L = summary_lines(F, eid)
        if not L:
            missing.append(eid)
            continue
        for k in ('fav', 'sp', 'tot'):
            x[k] = L[k]
        x['mlH'] = L['mlH'] if isinstance(x['mlH'], str) else int(L['mlH'])
        x['mlA'] = L['mlA'] if isinstance(x['mlA'], str) else int(L['mlA'])
        upd += 1
    for eid in missing:
        say('NEED: nfl summary', eid, '(lines missing from truncated week scoreboard)')
    g['games'] = [x for x in g['games'] if x['id'] not in final_ids]
    # injuries for remaining games
    if inj_new:
        teams = {t for x in g['games'] for t in (x['away'], x['home'])}
        oldmax = max([len(r[4]) for v in g['inj'].values() for r in v] + [200])
        g['inj'] = {t: [[r[0], r[1], SM[r[2]], r[3], r[4][:oldmax]] for r in inj_new.get(t, []) if r[2] in SM] for t in sorted(teams)}
    now = datetime.datetime.now(ET)
    g['asof'] = now.strftime('%a %b ') + str(now.day) + ', ' + now.strftime('%I:%M %p').lstrip('0') + ' ET'
    say('NFL GB week', wk, ': lines updated', upd, '| finished removed', len(final_ids), '| games now', len(g['games']))
    return jset(s, 'GB_DATA', g)


def nfl_rollover(s, F, inj_new, force=False):
    """When every game of the sidebar week is final, move the whole NFL view to the next week."""
    W = int(re.search(r'const NFL_SIDEBAR_WEEK = (\d+);', s).group(1))
    SCH = sched()
    if W >= 18 or str(W + 1) not in SCH:
        return s
    # never roll over while any game of the week is still unplayed (the weekly scoreboard can be truncated
    # and nflsched.json may be missing its last game, so also check what GB_DATA still lists)
    gb, _, _ = jget(s, 'GB_DATA')
    if gb.get('games'):
        say('NFL rollover skipped: GB_DATA still lists', len(gb['games']), 'unplayed game(s)')
        return s
    last = max(et_dt(g[1]) for g in SCH[str(W)])
    if datetime.datetime.now(ET) < last + datetime.timedelta(hours=5):
        say('NFL rollover skipped: week', W, 'last kickoff', last.strftime('%a %b %d %I:%M %p'), 'not over yet')
        return s
    names = team_names(s)
    playing = set()
    for g in SCH[str(W)]:
        for a in g[2].split(' @ '):
            playing.add(tk(a))
    lines = s.split('\n')
    done = set()
    for l in lines:
        m = TL.match(l)
        if m:
            if any(g['week'] == f'Week {W}' for g in json.loads(m.group(8))):
                done.add(m.group(3))
    # multi-line team records
    for t in playing - done:
        ai = next((n for n, l in enumerate(lines) if l.strip() == f'abbr: "{t}",'), None)
        if ai is not None:
            ri = next(n for n in range(ai, ai + 8) if lines[n].strip().startswith('record:'))
            gl = lines[ri + 2]
            if f'"week":"Week {W}"' in gl:
                done.add(t)
    if playing - done and not force:
        return s
    say('NFL rollover: Week', W, '->', W + 1)
    s = s.replace(f'const NFL_SIDEBAR_WEEK = {W};', f'const NFL_SIDEBAR_WEEK = {W + 1};', 1)
    # dropdown options up to the new week, new week selected
    s = s.replace(' selected>', '>', 1) if f'<option value="{W}" selected>' in s else s
    s = s.replace(f'<option value="{W}" selected>Week {W}</option>', f'<option value="{W}">Week {W}</option>', 1)
    for w in range(1, W + 2):
        if f'<option value="{w}"' not in s:
            s = s.replace(f'<option value="{w - 1}">Week {w - 1}</option>', f'<option value="{w - 1}">Week {w - 1}</option>\n      <option value="{w}">Week {w}</option>', 1)
    s = re.sub(r'<option value="%d">Week %d</option>' % (W + 1, W + 1), '<option value="%d" selected>Week %d</option>' % (W + 1, W + 1), s, count=1)
    # next week's Game Breakdown from the week scoreboard
    body = F.nflweek.get(W + 1)
    if not body:
        say('NEED: nfl week scoreboard (https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates=2026&seasontype=2&week=%d)' % (W + 1))
        return s
    games = []
    for p in event_segments(body):
        eid = re.match(r'"id":"(\d+)"', p).group(1)
        dt = re.search(r'"date":"([^"]*)"', p).group(1)
        nm = re.search(r'"shortName":"(\w+) (?:@|VS) (\w+)"', p)
        if not nm:
            continue
        L = seg_lines(p) or summary_lines(F, eid)
        ind = re.search(r'"indoor":(true|false)', p)
        if not L:
            say('NEED: nfl summary', eid, '(lines for new week)')
            continue
        games.append({'id': eid, 'away': tk(nm.group(1)), 'home': tk(nm.group(2)), 't': dt, 'fav': L['fav'], 'sp': L['sp'], 'tot': L['tot'], 'mlA': L['mlA'], 'mlH': L['mlH'], 'dome': bool(ind and ind.group(1) == 'true')})
    g, _, _ = jget(s, 'GB_DATA')
    g['week'] = W + 1
    g['games'] = games
    if inj_new:
        teams = {t for x in games for t in (x['away'], x['home'])}
        g['inj'] = {t: [[r[0], r[1], SM[r[2]], r[3], r[4][:200]] for r in inj_new.get(t, []) if r[2] in SM] for t in sorted(teams)}
    say('NFL GB new week', W + 1, ':', len(games), 'games')
    return jset(s, 'GB_DATA', g)


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=['scores', 'full'])
    ap.add_argument('--dir', required=True)
    ap.add_argument('--score-date', required=True, help='YYYYMMDD (ET) of games to add')
    ap.add_argument('--slate-date', help='YYYYMMDD (ET) of the slate for the NHL Game Breakdown (full mode)')
    ap.add_argument('--in', dest='inp', default='index.html')
    ap.add_argument('--out', default=None)
    ap.add_argument('--force-rollover', action='store_true')
    a = ap.parse_args()
    out = a.out or a.inp
    F = Files(a.dir)
    say('files loaded:', len(F.raw), '| scoreboards', len(F.sb), '| boxes', len(F.box))
    s = open(a.inp, encoding='utf-8').read()
    n0 = len(s)
    s = add_nhl(s, F, a.score_date)
    s = add_nba(s, F, a.score_date)
    s = add_nfl(s, F, a.score_date)
    if a.mode == 'full':
        slate = a.slate_date or a.score_date
        s = extend_schedules(s, F)
        s = nhl_gb(s, F, slate)
        s, inj_new = nfl_injuries(s, F, slate)
        s = nfl_gb(s, F, inj_new, slate)
        s = nfl_rollover(s, F, inj_new, force=a.force_rollover)
    open(out, 'w', encoding='utf-8').write(s)
    say('written', out, len(s) - n0, 'bytes change')
    needs = [r for r in REPORT if r.startswith('NEED:')]
    print('NEEDS_COUNT', len(needs))


if __name__ == '__main__':
    main()
