"""図面間照合（不備検知）: スケルトン・シーケンス・内部配置図を突き合わせ、
①部品の欠員 ②機器・定格の不整合 を検出する（茂泉様方針 0bc-103/0bc-104）。

本システムの目的は「手本への合わせ込み」ではなく、
  1. 3図面（スケルトン/シーケンス/内部配置図）の不一致を『不備』として検知し設計へ差し戻す
  2. 整合した図面に対し 1〜3人目工程を自動生成する
の2点。本モジュールは 1 の中核（図面間照合）。

出力は3区分（◎誤答ゼロ・迷ったら△）:
  - 確定不備: 明確な不整合（同一機器の型式/容量が図で食い違う）
  - 要確認 : 設計者により解釈が変わる曖昧案件（LugTB↔中継TB は同一/別物が設計者次第=0bc-104）
  - OK     : 正規化後に整合

名称正規化で誤検知を抑制:
  NFKC(全半角) / 別名(分割形電流センサ↔CT, R-RY↔RRY, R-TR↔RT, エネルギー計測ユニット/増設ユニット↔EMU) /
  DEVICE名の埋め込み番号分離(TB中継11→TB中継+11) / DEVICE1の冗長接頭除去(CT配下'CT11'→'11') /
  併記型番(配置図'EMU-CT50/CT100'=どちらも可=トークン包含で一致)。

シート分類は classify_sheets が内容(系列/機器数/寸法数/艤装)から2群(機能図/内部配置図)へ
自動分類し、全命名系(フラット E/F/D/G・新 H/G)に対応(全24盤で分類成立・回帰ゼロ確認済)。
DEFAULT_GROUPS は後方互換用の明示指定例(groups 引数で渡した場合のみ使用)。
"""
import glob
import os
import re
import unicodedata
import collections

DEFAULT_GROUPS = {
    'スケルトン': ['H001', 'H002', 'H003', 'H004'],
    'シーケンス': ['H005'],
    '計測': ['H101', 'H102'],
    '内部配置図': ['G002'],
}
ALIAS = {
    '分割形電流センサ': 'CT', 'リモコンリレー': 'RRY', 'R-RY': 'RRY',
    'リモコントランス': 'RT', 'R-TR': 'RT',
    'エネルギー計測ユニット': 'EMU', 'エネルギー計測': 'EMU',
    'エネルギー計測表にユニット': 'EMU', '増設ユニット': 'EMU',
}
# 機能図に出ない艤装・付属・枠・図面情報 → 照合対象外
SKIP = {'系統情報', '分岐ブレーカ', 'ロックカバー', '機器番号', 'おめかしスポンジ',
        '低圧クリート', '吊りボルト', 'CABLE', 'CH', 'PL', 'TBL'}
# 内部配置図で一括表示(DEVICE1空の1個で全数)される型 → 個別の欠員照合をしない
GROUPED_LAYOUT = {'RRY', 'T/U', 'T/U-IN', 'PL', 'RT'}
# 個別照合する電気機器型
TRACK = {'CT', 'T/U', 'T/U-IN', 'CPU', 'EMU', 'TB中継', 'LugTB', 'RRY', 'RT'}
# 設計者により同一/別物が変わる→欠員でなく要確認(0bc-104)
AMBIG_PAIRS = [('LugTB', 'TB中継')]
RATING_KEYS = ('TYPE', 'CMNTJ1', 'SPEC1', 'SPEC5')
# 同一機器型で同一の型式差がこの件数以上反復したら「作図流儀」とみて要確認に集約
# (真の不整合は散発するという経験則。安全側=迷ったら△)。
SYSTEMIC = 3

# 自動シート分類用: 内部配置図の艤装・扉金物語彙(どれかを含めば配置図寄り)
_LAYOUT_HW = ('吊りボルト', '低圧クリート', 'おめかしスポンジ', 'クリート', 'スポンジ',
              'ハンドル', 'ﾊﾝﾄﾞﾙ', 'ドアストッパー', 'ドアスト', '検針窓', 'ワイドバー', 'ﾜｲﾄﾞﾊﾞｰ')
_CLASSIFY_SKIP_SERIES = ('P', 'Z')

try:
    import ezdxf
except Exception:  # pragma: no cover
    ezdxf = None


def _sheet_sig(path):
    """シートの内容シグネチャ(機器数/艤装数/寸法数/線分数)。"""
    try:
        msp = ezdxf.readfile(path).modelspace()
    except Exception:
        return None
    ndev = hw = nseg = ndim = 0
    for e in msp:
        tp = e.dxftype()
        if tp == 'INSERT' and e.attribs:
            dev = _nfkc(next((x.dxf.text for x in e.attribs
                              if x.dxf.tag == 'DEVICE'), '') or '')
            if dev:
                ndev += 1
                if any(h in dev for h in _LAYOUT_HW):
                    hw += 1
        elif tp in ('LINE', 'LWPOLYLINE'):
            nseg += 1
        elif tp == 'DIMENSION':
            ndim += 1
    return dict(ndev=ndev, hw=hw, nseg=nseg, ndim=ndim)


def classify_sheets(panel_dir):
    """図面シートを内容から2群に自動分類: {'機能図': [...], '内部配置図': [...]}。
    内部配置図: D系列(フラット流儀=D内部配置/G外形)があればそれ。無ければG系列の
    器具配置候補(艤装 or 寸法多+機器多)から機器数が最多の半分以上の充実シートのみ
    (扉/外形の疎なGは機能図側へ)。機能図: 残りの回路図。全命名系(E/F/D/G・H/G)に対応。"""
    if ezdxf is None:
        raise RuntimeError('ezdxf 未導入')
    sheets = []
    for p in sorted(glob.glob(f'{panel_dir}/図面データ_*.dxf')
                    + glob.glob(f'{panel_dir}/図面データ_*.DXF')):
        m = re.search(r'-([A-Za-z])(\d+)\.(?:dxf|DXF)$', os.path.basename(p))
        if not m:
            continue
        series, code = m.group(1).upper(), m.group(1) + m.group(2)
        if series in _CLASSIFY_SKIP_SERIES:
            continue
        s = _sheet_sig(p)
        if not s or s['ndev'] == 0:
            continue
        sheets.append((code, series, s))

    d_sheets = [c for c, sr, s in sheets if sr == 'D']
    if d_sheets:
        layout = d_sheets
    else:
        g_cand = [(c, s) for c, sr, s in sheets
                  if sr == 'G' and (s['hw'] >= 1 or (s['ndim'] >= 15 and s['ndev'] >= 10))]
        mx = max((s['ndev'] for _, s in g_cand), default=0)
        layout = [c for c, s in g_cand if s['ndev'] >= max(10, mx * 0.5)]
    lay = set(layout)
    func = [c for c, sr, s in sheets if c not in lay
            and not (sr == 'G' and s['nseg'] < 30 and s['ndim'] >= 15 and s['ndev'] < 10)]
    return {'機能図': func, '内部配置図': layout}


def _nfkc(s):
    return unicodedata.normalize('NFKC', s or '').strip()


def _alias(dev):
    d = _nfkc(dev)
    for k, v in ALIAS.items():
        if d == k or d.startswith(k):
            return v
    return d


def device_key(dev, d1):
    """(機器型, 番号) に正規化。埋め込み番号分離・別名・冗長接頭除去・NFKC。"""
    a = _alias(dev)
    d1 = _nfkc(d1)
    # DEVICE名末尾の埋め込み番号を基底から分離(例 'TB中継11'→基底'TB中継'・番号'11')。
    # DEVICE1 が空なら埋め込み番号を採番に採用。'T/U' は語尾の扱いを除外。
    m = re.match(r'^(.*?[^\d])(\d+)$', a)
    if m and m.group(1) not in ('T/U',):
        a = m.group(1)
        if not d1:
            d1 = m.group(2)
    if a and d1.upper().startswith(a.upper()):
        rest = d1[len(a):]
        if rest and rest[0] in '-0123456789':
            d1 = rest.lstrip('-')
    return (a, d1)


# 内部配置図が可変部を伏せる伏字(テンプレ型番)。これを含む側はワイルドカード扱い。
_PLACEHOLDER = '□ロ☐■＊*×✕✖'


def _toks(t):
    # 括弧は除去(SW-03/2E ↔ SW-03(/2E) を一致させる)
    t = re.sub(r'[()（）]', '', _nfkc(t).upper())
    return set(x for x in re.split(r'[-/ ]+', t) if x)


def _ph_match(tmpl, other):
    """tmpl に伏字(□等)があれば、伏字を .* としたパターンで other に一致するか。"""
    if not any(c in tmpl for c in _PLACEHOLDER):
        return None
    t = re.sub(r'[()（）]', '', _nfkc(tmpl).upper())
    o = re.sub(r'[()（）]', '', _nfkc(other).upper())
    # 伏字の連続を 1 つの .* に、他はリテラルとして照合(末尾の極数等は許容)
    pat = ''.join('.*' if c in _PLACEHOLDER else re.escape(c) for c in t)
    pat = re.sub(r'(\.\*)+', '.*', pat)
    return re.fullmatch(pat + r'.*', o) is not None


def type_consistent(a, b):
    """型式が整合すればOK。伏字(□テンプレ)はワイルドカード、括弧は無視、
    併記型番(EMU-CT50/CT100)はトークン包含で吸収。"""
    na, nb = _nfkc(a).upper(), _nfkc(b).upper()
    if not na or not nb:
        return True
    m = _ph_match(na, nb)
    if m is None:
        m = _ph_match(nb, na)
    if m is not None:
        return m
    ta, tb = _toks(a), _toks(b)
    if not ta or not tb:
        return True
    return ta <= tb or tb <= ta


def _extract(panel_dir, sheets):
    out = {}
    for h in sheets:
        for p in (glob.glob(f'{panel_dir}/図面データ_*{h}*.DXF')
                  + glob.glob(f'{panel_dir}/図面データ_*{h}*.dxf')):
            for i in ezdxf.readfile(p).modelspace().query('INSERT'):
                if not i.attribs:
                    continue
                a = {x.dxf.tag: (x.dxf.text or '').strip() for x in i.attribs}
                dev = _nfkc(a.get('DEVICE', ''))
                if not dev or dev in SKIP:
                    continue
                if _nfkc(a.get('DEVICE1', '')) == '*':
                    continue
                k = device_key(dev, a.get('DEVICE1', ''))
                out.setdefault(k, {}).update({rk: a[rk] for rk in RATING_KEYS if a.get(rk)})
    return out


def check(panel_dir, groups=None):
    """panel_dir 配下の図面を照合し {defect, review, missing} を返す。
    groups 省略時は classify_sheets で全命名系(E/F/D/G・H/G)を自動分類する。"""
    if ezdxf is None:
        raise RuntimeError('ezdxf 未導入')
    if groups is None:
        groups = classify_sheets(panel_dir)
    g = {n: _extract(panel_dir, s) for n, s in groups.items()}
    func = {}
    for n in groups:
        if n == '内部配置図':
            continue
        for k, v in g[n].items():
            func.setdefault(k, {}).update(v)
    layout = g.get('内部配置図', {})

    defect, review, missing = [], [], []
    ambig_types = {d for pair in AMBIG_PAIRS for d in pair}
    func_amb = sorted({d for (d, _) in func if d in ambig_types})
    lay_amb = sorted({d for (d, _) in layout if d in ambig_types})
    if func_amb or lay_amb:
        detail = f'機能図={func_amb or "無"} / 配置図={lay_amb or "無"}'
        if func_amb and lay_amb:
            review.append(('LugTB/中継TB', f'ラグ/中継端子台の名称対応を要確認({detail})'))
        else:
            review.append(('LugTB/中継TB', f'一方のみに存在=同一か欠員か要確認({detail})'))

    for k in func:
        dev, _ = k
        if dev in ambig_types or dev not in TRACK or dev in GROUPED_LAYOUT:
            continue
        if k not in layout:
            missing.append((k, '機能図に在り→内部配置図に無い'))
    for k in layout:
        dev, _ = k
        if dev in ambig_types or dev not in TRACK or dev in GROUPED_LAYOUT:
            continue
        if k not in func:
            missing.append((k, '内部配置図に在り→機能図に無い'))

    raw = []
    for k in set(func) | set(layout):
        byd = {n: m[k]['TYPE'] for n, m in g.items() if k in m and m[k].get('TYPE')}
        if len(byd) >= 2:
            vals = list(byd.values())
            if not all(type_consistent(vals[0], v) for v in vals[1:]):
                raw.append((k, 'TYPE', byd))
    # 同一機器型で同一の型式差が反復(≥SYSTEMIC)するものは作図流儀とみなし要確認へ1行集約。
    # 単発(散発)の差は真の不整合候補として確定に残す(安全側: 迷ったら△=要確認)。
    buckets = collections.defaultdict(list)
    for k, rk, byd in raw:
        sig = (k[0], tuple(sorted(byd.items())))
        buckets[sig].append((k, byd))
    for (dev, items_sig), members in buckets.items():
        if len(members) >= SYSTEMIC:
            nums = ', '.join(sorted(k[1] for k, _ in members))
            vals = ' / '.join(f'{n}={v}' for n, v in items_sig)
            review.append((f'{dev}(型式差×{len(members)})',
                           f'同一型式差が{len(members)}件反復=流儀か不整合か要確認 [{vals}] 対象:{nums}'))
        else:
            for k, byd in members:
                defect.append((k, 'TYPE', byd))
    return {'defect': defect, 'review': review, 'missing': missing}


def format_report(panel, res):
    out = [f'===== {panel} 図面間照合 =====',
           f'[確定不備:機器・定格の不整合] {len(res["defect"])}件']
    for k, rk, byd in sorted(res['defect']):
        out.append(f'   ★ {k[0]}-{k[1]} {rk}: {byd}')
    out.append(f'[要確認] {len(res["review"])}件')
    for name, why in sorted(res['review']):
        out.append(f'   ? {name}: {why}')
    out.append(f'[部品の欠員] {len(res["missing"])}件')
    for k, why in sorted(res['missing']):
        out.append(f'   × {k[0]}-{k[1]}: {why}')
    return '\n'.join(out)


if __name__ == '__main__':
    import sys
    for d in sys.argv[1:]:
        print(format_report(os.path.basename(d.rstrip('/')), check(d)))
