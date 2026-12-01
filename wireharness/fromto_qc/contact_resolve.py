# -*- coding: utf-8 -*-
"""接点シンボルの端子番号(ピン)を解決し、edge_trace で '?' になる接点を実番号候補にする。

シーケンス図では、機器本体(ブロック LA_*)は TERMINAL 属性でピンを持つが、ラダー中に
散在する『接点シンボル』は TERMINAL が空で、現状 '?' になる(全製番で a接点63/警報40/b接点24 等)。
接点の種別はブロック名で分かる:
  _LS_A*  = a接点(NO)      _LS_B*  = b接点(NC)
  _LS_AH* = a接点(警報)     _LS_BH* = b接点(警報)      _LS_CH* = c接点(切替)
標準ピン(JIS/IEC 補助接点): a接点=13-14・23-24…／b接点=11-12・21-22…／コイル=A1-A2。

ただし動力用(52 等)は同種接点が多数(13-14/53-54/73-74/83-84)でピンが一意に決まらない。
そこで『機器内にその種別の接点が1つだけ』の時のみ標準ピンを候補にする(確度:精査=人が確認)。
複数ある時は機器＋種別のみ返し、ピンは確定しない(要確認)。これにより ◎誤答ゼロ を保つ。

本モジュールは図面を読むだけの純解析。edge_trace への差し込みは別途(段階導入)。
"""
import collections
import re

import ezdxf

from . import contact_pins
from . import cross_learn
from . import terminals as _terminals_lib


def is_aux_relay(device_base):
    """補助リレーか(記号末尾が X: 86X/FX/CX/TX/ALX/AX 等)。
    標準の補助接点付番(NO=n3-n4/NC=n1-n2)が素直に当たる機器。
    動力用接触器(52 等)は同種接点が多数でピンが一意に決まらない→対象外。"""
    b = re.sub(r'[\s\-].*$', '', str(device_base or '').upper())   # 'ALX-1'→'ALX'
    b = b.rstrip('0123456789')
    return b.endswith('X')


def contact_type(block_name):
    """ブロック名 → 接点種別。'a'/'b'/'a_alarm'/'b_alarm'/'c'/None。"""
    b = (block_name or '').upper()
    if not b.startswith('_LS'):
        return None
    head = b[:8]
    if 'AH' in head:
        return 'a_alarm'
    if 'BH' in head:
        return 'b_alarm'
    if 'CH' in head:
        return 'c'
    if b.startswith('_LS_A'):
        return 'a'
    if b.startswith('_LS_B'):
        return 'b'
    return None


# 接点種(内部type) → 確認マーカーの接点種文字(a/b/aL/bL/c)。pin_confirm キーの綴りの正本。
_MARK_LETTER = {'a': 'a', 'b': 'b', 'a_alarm': 'aL', 'b_alarm': 'bL', 'c': 'c'}


def contact_marker(ct, ordinal):
    """接点種(a/b/a_alarm/b_alarm/c)と序数(1始まり・読み順) → マーカー '<接点種文字><序数>'。
    例 contact_marker('a',1)='a1', contact_marker('a_alarm',2)='aL2'。
    pin_confirm キー '<機器>:<marker>' の後半＝確認UI・採点パスで共有する正本の綴り(茂泉様確定)。"""
    return f'{_MARK_LETTER.get(ct, ct)}{int(ordinal)}'


def pin_confirm_key(dev, ct, ordinal):
    """確認UIが seiban_config.set_pin_confirm に渡すキー '<機器>:<接点種><序数>' を組み立てる。
    例 pin_confirm_key('52-101','a',1)='52-101:a1'。読む側(cross_learn/contact_resolve)と同一規約。"""
    return f'{dev}:{contact_marker(ct, ordinal)}'


def _std_pins(ctype, nth):
    """接点種別と第n接点(1始まり) → 標準ピン対。a接点=NO(n3-n4)/b接点=NC(n1-n2)。
    contact_pins.nth_aux を使う。種別不明は None。"""
    if ctype in ('a', 'a_alarm'):
        return contact_pins.nth_aux('NO', nth)
    if ctype in ('b', 'b_alarm'):
        return contact_pins.nth_aux('NC', nth)
    return None


def _sym(d):
    dev, no = d.get('DEVICE', ''), d.get('DEVICE1', '')
    return f'{dev}-{no}' if no else dev


def scan(draw_paths):
    """図面群 → {機器sym: {'unlabeled': [{'type','x','y'}...], 'labeled_pins': set()}}。
    unlabeled = TERMINAL が空の接点シンボル(=現状 '?')。labeled_pins = 本体等で番号済のピン。"""
    devs = collections.defaultdict(lambda: {'unlabeled': [], 'labeled_pins': set(),
                                             'type': '', 'parts': ''})
    for p in (draw_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            if not d.get('DEVICE'):
                continue
            sym = _sym(d)
            # 機種(型式/部品カテゴリ)は本体ブロック(LA_*)に載る。接点ブロックには無い。
            # 同一機器の別INSERTから拾って保持し、接点のピン配列推論に使う。
            if d.get('TYPE'):
                devs[sym]['type'] = d['TYPE']
            if d.get('PARTS'):
                devs[sym]['parts'] = d['PARTS']
            names = []
            for k in ('TERMINAL1', 'TERMINAL2', 'TERMINAL3', 'TERMINAL4', 'TERMINAL5', 'TERMINAL6'):
                if d.get(k):
                    names += [x.strip() for x in d[k].split(',') if x.strip()]
            ct = contact_type(ins.dxf.name)
            if names:
                devs[sym]['labeled_pins'].update(names)
            elif ct:                      # 番号なしの接点シンボル
                devs[sym]['unlabeled'].append(
                    {'type': ct, 'base': d.get('DEVICE', ''),
                     'x': ins.dxf.insert.x, 'y': ins.dxf.insert.y,
                     'tb': d.get('TB', ''), 'deg': ins.dxf.rotation or 0})
    return devs


def _rot(dx, dy, deg):
    import math
    r = math.radians(deg or 0)
    c, s = math.cos(r), math.sin(r)
    return (dx * c - dy * s, dx * s + dy * c)


def _tb_endpoints(u):
    """接点シンボル1個 → 端子点の座標リスト[(x,y)...]（TBオフセット＋回転）。"""
    nums = [float(n) for n in re.findall(r'-?\d+\.?\d*', u.get('tb', ''))]
    pts = list(zip(nums[0::2], nums[1::2]))
    out = []
    for dx, dy in pts:
        rx, ry = _rot(dx, dy, u.get('deg', 0))
        out.append((round(u['x'] + rx, 1), round(u['y'] + ry, 1)))
    return out


def resolve(draw_paths):
    """図面群 → 接点シンボルのピン解決候補。
    戻り: [{'device','type','pins'(対 or None),'confidence','basis'}]。
      ・機器内にその種別の接点が1つだけ → 標準ピンを候補(確度:精査)。
      ・複数 → ピン未確定(要確認、機器＋種別のみ)。
    ◎誤答ゼロ: 確定は出さない(全て人の確認前提)。"""
    out = []
    for sym, info in scan(draw_paths).items():
        by_type = collections.Counter(u['type'] for u in info['unlabeled'])
        seen = collections.Counter()
        for u in sorted(info['unlabeled'], key=lambda z: (-z['y'], z['x'])):
            ct = u['type']
            idx = seen[ct]
            seen[ct] += 1
            relay = is_aux_relay(u.get('base', sym))
            pins = _std_pins(ct, idx + 1)
            # 確認UI/採点パス共有の正本キー(<機器>:<接点種><序数>)。ユーザはこのキーで端子を確認する。
            marker = contact_marker(ct, idx + 1)
            ckey = pin_confirm_key(sym, ct, idx + 1)
            # 確実に出せるのは『補助リレーで、その種別の接点が機器内に1つ』の時のみ。
            if relay and by_type[ct] == 1 and pins:
                out.append({'device': sym, 'type': ct, 'pins': pins,
                            'confidence': '確度:精査', 'x': u['x'], 'y': u['y'],
                            'marker': marker, 'confirm_key': ckey,
                            'basis': f'補助リレーの{ct}接点が1つ→標準ピン(NO=n3n4/NC=n1n2)候補'})
            else:
                # 動力用(52等)/多接点はピン未確定(機器＋種別のみ)。参考ピンは pins_guess。
                reason = '動力用/非リレー' if not relay else f'{ct}接点が複数'
                out.append({'device': sym, 'type': ct, 'pins': None, 'pins_guess': pins,
                            'confidence': '要確認', 'x': u['x'], 'y': u['y'],
                            'marker': marker, 'confirm_key': ckey,
                            'basis': f'{reason}→ピン未確定(要確認)'})
    return out


# 接点種別 → 要確認マーカー(多接点でピンが一意に決まらない時に使う)
_TYPE_MARK = {'a': 'a?', 'b': 'b?', 'a_alarm': 'aL?', 'b_alarm': 'bL?', 'c': 'c?'}


def _kind_of(ct):
    if ct in ('a', 'a_alarm'):
        return 'NO'
    if ct in ('b', 'b_alarm'):
        return 'NC'
    return None


def _model_pairs(type_str, parts, kind):
    """型式/部品カテゴリ → その機種の接点ピン対(極順)。
    リレー(RU4S/RU2S/R87F 等＝com/no/nc を持つパターン)のみ対応。
    kind='NO'→各極(COM,NO)、'NC'→各極(COM,NC)。
    接触器(aux式)・不明・NO/NC以外は None(→従来の汎用nth_auxへフォールバック)。
    例 RU4S: NO=[('9','5'),('10','6'),('11','7'),('12','8')]。手本の86X(RU4S)に一致。"""
    if kind not in ('NO', 'NC'):
        return None
    try:
        pat = _terminals_lib.resolve_pattern(parts or '', type_str or '')
        p = _terminals_lib.library()['patterns'].get(pat) if pat else None
    except Exception:
        p = None
    if not p or 'com' not in p or 'no' not in p or 'nc' not in p:
        return None
    com = list(p['com'])
    side = list(p['no'] if kind == 'NO' else p['nc'])
    return [(com[i], side[i]) for i in range(min(len(com), len(side)))]


def _pin_pool(inv_pairs, kind, n, base_pairs=None):
    """機器＋接点種別に対し、n個分のピン対を『小さい順・重複なし』で用意する。
    方針(ユーザー整理: 同種接点は電気的に等価＝空き端子を小さい順に割付、正解は機能で判定):
      0) base_pairs(機種別の実ピン配列=RU4S等)があれば最優先で使う。接触器式の汎用補完はしない
         (機種に実在しないピンを作らない＝86Xの23/24/33/34誤りを防ぐ)。
      1) 学習在庫(contact_inventory, ④由来の実番号)を順に使う(実番号の忠実性を優先)。
      2) base_pairs が無い機器のみ、足りない分を標準nth接点規約(NO 13-14,23-24…)で補完。
    kind が NO/NC でない(c接点=切替等)は補完しない → 空(マーカー=要確認のまま、◎誤答ゼロ)。"""
    pool = [tuple(p) for p in inv_pairs]
    seen = set(pool)
    # 0) 機種別の標準対(RU4S等)を優先補充。
    for p in (base_pairs or []):
        if len(pool) >= n:
            break
        tp = tuple(p)
        if tp not in seen:
            pool.append(tp)
            seen.add(tp)
    # 2) 機種が特定できない(base_pairs=None)場合のみ、従来の汎用nth_aux補完。
    #    機種特定済みで極数が足りない分は割り付けない(要確認のまま＝◎誤答ゼロ)。
    if base_pairs is None and kind in ('NO', 'NC') and len(pool) < n:
        k = 1
        while len(pool) < n:
            p = contact_pins.nth_aux(kind, k)
            if not p:
                break
            if p not in seen:
                pool.append(p)
                seen.add(p)
            k += 1
            if k > n + len(seen) + 8:          # 安全弁(無限ループ防止)
                break
    return pool[:n]


# 遮断器(MCCB/ELCB)の警報接点の標準端子: ALc=共通, ALa=a接点側, ALb=b接点側(④で確認)。
_ALARM_PINS = {'a_alarm': ('ALc', 'ALa'), 'b_alarm': ('ALc', 'ALb')}


def _is_breaker(sym):
    return cross_learn.device_type(sym).upper().startswith(('MCCB', 'ELCB'))


def resolve_points(draw_paths, markers=False, inv=None, learned=None):
    """接点候補を『端点座標単位』で返す。戻り: {(device, x, y): pin}。
    edge_trace の '?' 端点を (device, 近傍座標) で引いて置換するための地図。
    割付規則(現場確認・ユーザー整理): 同種接点は電気的に等価なので『空き端子を小さい順に割付』。
    標準a/b接点(図面の_LS_A/_LS_B=NO/NC)は機器型を問わず割り付ける(_pin_pool):
    ・学習在庫(contact_inventory, ④由来の実番号)を優先し、足りない分は標準nth接点規約
      (NO 13-14,23-24… / NC 11-12,21-22…)で重複なく補完。読み順に第1,2,3…接点を割付。
    ・遮断器(MCCB/ELCB)の警報接点 → ALc/ALa/ALb(警報端子)。
    ・c接点(切替/位置接点=_LS_C)は NO/NC 一律でないため割り付けない → markers=True なら c? マーカー
      (要確認)。◎誤答ゼロ(標準a/bは機能等価なので割付自由、正解判定は実番号でなく同じ機能の端子かで見る。
      曖昧なc接点は△=要確認のまま)。

    ユーザ確認ピン(cross_learn.learned_pins)を最優先で反映(本番=採点パスへ直結):
      現場でユーザが pin_confirm した接点ピンを製番横断(≥2製番・矛盾なし=◎誤答ゼロ)で規則化した
      {(機器型, マーカー): ピン} を `learned` で受け取る(None→自動ロード)。マーカーは
      '<接点種><序数>'(読み順1始まり。例 a接点1個目=a1, b接点2個目=b2)で pin_confirm キーの
      '機器:マーカー' の後半と一致させる。確認値は当該接点の『接点側端子』(COMでない側=下端子)を
      上書きし、COM側はモデル/在庫の値を保つ。未確認(=空)なら一切変化せず回帰ゼロ。これにより
      device_register(機種登録→terminal_library)・contact_inventory(手本学習)に加え、
      ユーザの接点ピン確認も build_sheet(本番From-To)へ効くようになる。"""
    from . import contact_inventory
    inv = inv if inv is not None else contact_inventory.load()
    if learned is None:
        try:
            from . import cross_learn as _cl
            learned = _cl.learned_pins()
        except Exception:
            learned = {}
    pt_pin = {}
    for sym, info in scan(draw_paths).items():
        dt = cross_learn.device_type(sym)
        groups = collections.defaultdict(list)
        for u in info['unlabeled']:
            groups[u['type']].append(u)
        for ct, us in groups.items():
            us_sorted = sorted(us, key=lambda z: (-z['y'], z['x']))   # 読み順(割付順)
            kind = _kind_of(ct)
            inv_pairs = [tuple(p) for p in inv.get(cross_learn.device_type(sym), {}).get(kind, [])]
            # 機種(RU4S等)が分かれば、その実ピン配列を優先(接触器式テンプレの誤りを防ぐ)。
            base = _model_pairs(info.get('type', ''), info.get('parts', ''), kind)
            pool = _pin_pool(inv_pairs, kind, len(us_sorted), base_pairs=base)
            breaker_alarm = ct in _ALARM_PINS and _is_breaker(sym)
            for i, u in enumerate(us_sorted):
                eps = _tb_endpoints(u)
                if len(eps) != 2:
                    continue
                top, bot = sorted(eps, key=lambda p: -p[1])     # 上(大y)が先
                if breaker_alarm:
                    pins = _ALARM_PINS[ct]                      # 遮断器の警報接点(ALc/ALa/ALb)
                elif i < len(pool):
                    pins = pool[i]                             # 標準a/b接点=機能正しいピンを小さい順に
                else:
                    pins = None                                # c接点(切替)等=未割付(マーカー=要確認)
                # ユーザ確認ピン(cross_learn)で接点側端子(下端子)を上書き(最優先)。
                # マーカー規約は contact_marker(正本)。pin_confirm キー '<機器>:<接点種><序数>' と一致。
                conf = learned.get((dt, contact_marker(ct, i + 1))) if learned else None
                if conf is not None:
                    com = pins[0] if pins else None
                    pins = (com, conf)
                if pins and pins[1] is not None:
                    if pins[0] is not None:
                        pt_pin[(sym, top[0], top[1])] = pins[0]
                    pt_pin[(sym, bot[0], bot[1])] = pins[1]
                elif markers:
                    mk = _TYPE_MARK.get(ct)
                    if mk:
                        pt_pin.setdefault((sym, top[0], top[1]), mk)
                        pt_pin.setdefault((sym, bot[0], bot[1]), mk)
    return pt_pin


def summary(draw_paths):
    """解決可否の集計。戻り: {'resolved':n(単一接点), 'ambiguous':m(複数接点), 'by_type':{...}}。"""
    r = resolve(draw_paths)
    resolved = [x for x in r if x['pins']]
    amb = [x for x in r if not x['pins']]
    bt = collections.Counter(x['type'] for x in resolved)
    return {'resolved': len(resolved), 'ambiguous': len(amb),
            'total': len(r), 'by_type': dict(bt)}
