# -*- coding: utf-8 -*-
"""作図規約に忠実な等電位ノード・トレーサ（茂泉様の読み方ルール）。

ルール:
  ① 接続ドット(_crossPoint1)のある交差 = 接続。無い交差 = ただの交差(非接続)。
  ② 線の端点が 別の線/機器端子/端子台ラグ に載る = 接続（T字・継続・端点接続）。
  ③ ドットの無い交差(線が互いに突き抜ける)は接続しない（誤結線防止）。

線は端点どうし・端点→線・ドット交差 でのみ繋ぎ、端子(機器)・端子台ラグを端点として拾う。
戻り: {号線: set(機器名 or 'TB')}
"""
import math
import os
import re
import collections
from .geometry import DrawingModel, norm, gousen_norm, UNFILLED_DEVICE1, _mk_sym
from . import terminal_db as _TDB

TOL = 18
_EXP_TB_ANNOT_TRACER = True
# 端子行き先注記『数字＋(TBn)』のペアリング: 既定ON。
# 1つの(TBn)ラベルが複数端子(例 MCDT1-TB2 の 3,4 / 11,12)の中央に置かれる図面では、
# 「各(TBn)に数字1個(dx<12)」では両脇の数字が取れず端子が丸ごと脱落する(5-21071 RS→TB2[11,12])。
# 『各数字→同バンド最寄り(TBn)』へ反転し、1:多の注記を正しく拾う(追加のみ=recall単調非減少)。
_TB_ANNOT_NEAREST = os.environ.get('TB_ANNOT_NEAREST', '1') != '0'
# 端子注記(TBn)の近傍に機器名テキスト(MCDTn 等)が在れば、その所属機器を端子名に接頭する。
# 既定ON。図面が『MCDT1』+『(TB2)』と明記=設計の所属=裏取り(推測でない)。これにより
# 端子名が手本(MCDT1-TB2)と一致し、かつ渡り判定でTB扱い除外されず盤間渡りが張れる。
# 近傍にMCDTn等が無ければ従来どおり 'TB-{台}'(非MCDT製番は不変=構造的に回帰ゼロ)。
_TB_ANNOT_OWNER = os.environ.get('TB_ANNOT_OWNER', '1') != '0'
# 端子台の所属機器として接頭を許す機器名(現状MCDTのみ。制御端子台を持つ特殊ユニット)。
_TB_OWNER_RE = re.compile(r'^(MCDT)(\d+)$')
_TB_OWNER_MAXDIST = 800.0
CROSS_DOT = '_crossPoint1'


def _is_cross_dot(name):
    """接続ドット(交差結線マーカー)か。ブロック名の大小表記ゆれ(_crossPoint1/_CROSSPOINT1)を吸収。
    同一図面内に両表記が混在する(実データ確認)ため大小無視で判定しないと接続ドットを取りこぼす。"""
    return str(name).lower() == CROSS_DOT.lower()


def _pt_seg(p, a, b):
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_ori(a, b):
    return 'V' if abs(a[0] - b[0]) < abs(a[1] - b[1]) else 'H'


def _oriented_senban(m):
    """号線ラベルを向き付きで返す [(号線, x, y, 'V'/'H'/None)]。
    V_SENBAN=縦線ラベル / H_SENBAN=横線ラベル。向きに一致する線だけに対応付けるため。"""
    out = []
    for e in m.msp:
        if e.dxftype() == 'INSERT' and e.dxf.name in ('V_SENBAN', 'H_SENBAN'):
            g = ''
            for at in (e.attribs or []):
                if at.dxf.tag == '線番':
                    g = gousen_norm(at.dxf.text or '')
            if g:
                out.append((g, e.dxf.insert.x, e.dxf.insert.y,
                            'V' if e.dxf.name == 'V_SENBAN' else 'H'))
    return out


def _assign_gousen(m, segs, find, max_ori=130, max_any=200):
    """号線ラベル→成分。向きが分かる場合は一致する線のみ(<=max_ori)に対応付け、誤associateを防ぐ。
    向き不明のラベルは従来どおり最近傍(<=max_any)。戻り: {号線: comp}"""
    labs = _oriented_senban(m)
    known = {(g, round(x), round(y)) for g, x, y, o in labs}

    def nearest(p, ori, maxd):
        best, bd = None, maxd
        for i, (a, b) in enumerate(segs):
            if ori and _seg_ori(a, b) != ori:
                continue
            d = _pt_seg(p, a, b)
            if d < bd:
                bd, best = d, i
        return find(best) if best is not None else None

    out = collections.defaultdict(set)
    for g, x, y, ori in labs:
        c = nearest((x, y), ori, max_ori)
        if c is not None:
            out[g].add(c)   # 同一号線が複数箇所に出る場合は全成分を集める
    # 向き情報の無い号線ラベル(m.senban)も補完（向き付きに無いもののみ）
    for (v, x, y), k in zip(m.senban, m.senban_kind):
        g = gousen_norm(v)
        if not g or (g, round(x), round(y)) in known or g in out:
            continue
        c = nearest((x, y), None, max_any)
        if c is not None:
            out[g].add(c)
    return out


def _attach_connectors(m, segs, find, comp_dev, tol=70):
    """コネクタ(DEVICE=CP)・場外参照を接続端点として拾う。
    CPはハーネスで場外(別シート/ケーブル)への接続端。線端がCP位置の近くにあれば接続。"""
    conns = []
    for e in m.msp:
        if e.dxftype() != 'INSERT' or not e.attribs:
            continue
        a = {at.dxf.tag: (at.dxf.text or '').strip() for at in e.attribs}
        if a.get('DEVICE', '') == 'CP':
            sym = 'CP' + ('-' + a['DEVICE1'] if a.get('DEVICE1') else '')
            conns.append((sym, e.dxf.insert.x, e.dxf.insert.y))
    if not conns:
        return
    for i, (p1, p2) in enumerate(segs):
        c = find(i)
        for p in (p1, p2):
            for (sym, cx, cy) in conns:
                if math.hypot(p[0] - cx, p[1] - cy) < tol:
                    comp_dev[c].add(sym)


_FRAME_LAYERS = {'TEMPLATE', 'ZUWAKU', 'INS_WAKU', 'TEMPLATE_HIDDEN', 'Defpoints',
                 'B_BOX', 'Dr_BOX', 'S_BOX', 'FA2_FRAME'}


def _attach_boxes(m, segs, find, comp_dev, margin=12):
    """線端が『描かれた四角形(機器・信号ボックス等)』の枠に入る場合、その箱を機器として接続。
    DEVICE属性の無い素の四角形(例: DC4-20mA信号ボックス)を拾う。枠(外形線)や巨大な枠は除外。"""
    boxes = []
    for e in m.msp:
        if e.dxftype() != 'LWPOLYLINE':
            continue
        if e.dxf.layer in _FRAME_LAYERS:
            continue
        pts = [(x, y) for x, y, *_ in e.get_points()]
        if not (4 <= len(pts) <= 6):
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        # 閉フラグ or 始点≒終点（頂点重複で閉じた矩形）を「閉」とみなす
        closed = bool(e.closed) or math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 2
        # 細長い端子ストリップ(幅広・薄い)は開いたU字ポリラインが多いので閉判定を要求しない
        strip = (w >= 800 and h < 90 and w < 2600)
        compact = closed and (30 < w < 1500 and 8 < h < 1500)
        if not (strip or compact):
            continue
        # ストリップは線が手前で止まる作図が多いので接続許容を広げる
        boxes.append((min(xs), min(ys), max(xs), max(ys), 60 if strip else margin))
    if not boxes:
        return
    ep = []
    for i, (p1, p2) in enumerate(segs):
        c = find(i)
        ep += [(p1[0], p1[1], c), (p2[0], p2[1], c)]
    for (x0, y0, x1, y1, mg) in boxes:
        cx, cy = round((x0 + x1) / 2), round((y0 + y1) / 2)
        for (ex, ey, c) in ep:
            if x0 - mg <= ex <= x1 + mg and y0 - mg <= ey <= y1 + mg:
                comp_dev[c].add(f'BOX@{cx},{cy}')


def _attach_devices_by_box(m, segs, find, comp_dev, margin=15):
    """線端が機器の外形枠に入る/接する場合、その機器を成分に接続（単線図の端子無し機器対策）。
    どの成分か曖昧にならないよう、枠に入る線端が属する成分にのみ付ける。"""
    devs = getattr(m, 'devices', [])
    # segsのインデックス→成分。端点を成分付きで持つ
    ep = []  # (x, y, comp)
    for i, (p1, p2) in enumerate(segs):
        c = find(i)
        ep.append((p1[0], p1[1], c))
        ep.append((p2[0], p2[1], c))
    for d in devs:
        x0, y0, x1, y1 = min(d.box[0], d.box[2]), min(d.box[1], d.box[3]), \
            max(d.box[0], d.box[2]), max(d.box[1], d.box[3])
        for (ex, ey, c) in ep:
            if x0 - margin <= ex <= x1 + margin and y0 - margin <= ey <= y1 + margin:
                comp_dev[c].add(d.sym)


BUS_MINLEN = 800   # 母線とみなす L_MAIN 線の最小長さ（短い L_MAIN=機器記号/端子枠を除外）


def _bus_label(a, b, sb, want, perp_tol=40, lead=250):
    """母線線(a,b)に対応する号線名を返す。号線ラベルは母線の端（リードイン）に
    置かれるので、端から大きく外れる（例: 101R ラベルがレール始点の150手前）。
    クランプ距離だと取りこぼすため:
      ・垂直距離(perp)で層を厳密に分離 … 50だけ離れて重なる母線(RC1/101R)を混同しない。
      ・軸方向は lead ぶん延長まで許容 … 端のリードインラベルを拾う。
    sb=[(号線, INSERT名, x, y)]。want=照合する SENBAN 名。戻り: 号線 or None。"""
    horiz = abs(b[0] - a[0]) >= abs(b[1] - a[1])
    rail = (a[1] + b[1]) / 2.0 if horiz else (a[0] + b[0]) / 2.0
    lo = min(a[0], b[0]) if horiz else min(a[1], b[1])
    hi = max(a[0], b[0]) if horiz else max(a[1], b[1])
    name, best = None, perp_tol
    for v, nm, x, y in sb:
        if nm != want:
            continue
        perp = abs((y if horiz else x) - rail)
        along = x if horiz else y
        if perp < best and (lo - lead) <= along <= (hi + lead):
            best, name = perp, v
    return name


def _bus_members(m, segs, find, comp_dev, tol=TOL, comp_terms=None):
    """母線（長い L_MAIN 線＋その線上の号線ラベル）に繋がる機器を、その母線号線ノードに集める。

    制御シートでは L_MAIN を配線追跡から除外している（端子ストリップと混在し号線を潰すため）。
    そのため母線に繋がる機器が取りこぼれる。母線は「横に長い1つの端子」なので、
    ここで別建てに拾う:
      ・母線 = L_MAIN の長い線（BUS_MINLEN 超）。名前 = その線上に載る H/V_SENBAN 号線。
      ・メンバー = 制御配線の端点が母線線上に“終端”する成分の機器（＝母線に結線）。
        交差（線の途中を横切るだけ）は端点が線上に無いので拾わない＝規約どおり。
    戻り:
      comp_terms=None … {母線号線: set(機器)}
      comp_terms あり … {母線号線: set((機器, 端子名))} 端子粒度
    過剰併合を避けるため、母線線は union-find に入れない（他号線を橋渡ししない）。
    """
    term_mode = comp_terms is not None
    msp = m.msp

    def ori(a, b):
        return 'H' if abs(b[1] - a[1]) < abs(b[0] - a[0]) else 'V'

    # 母線線を収集
    mains = []
    for e in msp:
        if e.dxftype() == 'LINE' and e.dxf.layer == 'L_MAIN':
            a = (round(e.dxf.start.x, 1), round(e.dxf.start.y, 1))
            b = (round(e.dxf.end.x, 1), round(e.dxf.end.y, 1))
            if math.hypot(b[0] - a[0], b[1] - a[1]) > BUS_MINLEN:
                mains.append((a, b))
    if not mains:
        return {}

    # 号線ラベル（母線名の候補）
    sb = []
    for e in msp:
        if e.dxftype() == 'INSERT' and e.dxf.name in ('V_SENBAN', 'H_SENBAN') and e.attribs:
            a = {at.dxf.tag: at.dxf.text for at in e.attribs}
            v = gousen_norm(a.get('線番', '') or '')
            if v:
                sb.append((v, e.dxf.name, e.dxf.insert.x, e.dxf.insert.y))

    def within_span(p, a, b, pad=30):
        return (min(a[0], b[0]) - pad <= p[0] <= max(a[0], b[0]) + pad
                and min(a[1], b[1]) - pad <= p[1] <= max(a[1], b[1]) + pad)

    out = collections.defaultdict(set)
    for (a, b) in mains:
        want = 'H_SENBAN' if ori(a, b) == 'H' else 'V_SENBAN'
        name = _bus_label(a, b, sb, want)
        if not name:
            continue
        for i, (p1, p2) in enumerate(segs):
            for p in (p1, p2):
                if _pt_seg(p, a, b) < tol and within_span(p, a, b):
                    if term_mode:
                        out[name] |= comp_terms.get(find(i), set())
                    else:
                        out[name] |= comp_dev.get(find(i), set())
        for t in m.terminals:
            if _pt_seg((t.x, t.y), a, b) < tol and within_span((t.x, t.y), a, b):
                out[name].add((t.device, (t.name or '?'), round(t.x, 1), round(t.y, 1))
                              if term_mode else t.device)
    return dict(out)


_METER_BLOCK_DEVICES = {'WHM', 'T/U-6A', 'T/U'}   # 内部端子円を持つ直接計器・計測ユニット。


def _attach_meter_block_terminals(m, segs, find, comp_terms, comp_dev, tol):
    """直接計器(WHM 等マルチ計器)の『ブロック定義内部に描かれた端子円＋相/信号ラベル』を
    端子として成分に追加する。直接計器は端子がブロック内の CIRCLE＋単字 TEXT(D/N/S 等)で
    表現され、通常の端子検出(m.terminals)に載らない→内部端子に来る L_CONTROL 実配線が
    どの機器にも繋がらず号線が落ちる(実データ 5-21058 の WHM D/N/S 計量チェーンで確認)。
    内部端子円を持つブロックのみ対象(受変電 WHM=LG_WHMRP-T 等は内部円なし=非対象=回帰ゼロ)。
    描かれた線を追うだけ(推測なし)。接続ドット/T字処理は既存の成分(find)が担うので、
    チェーン順は図面どおり正しく出る(粗い近接結合はしない)。"""
    def comp_near(p, t):
        best, bd = None, t
        for i, (a, b) in enumerate(segs):
            dd = _pt_seg(p, a, b)
            if dd < bd:
                bd, best = dd, i
        return find(best) if best is not None else None
    for e in m.msp:
        if e.dxftype() != 'INSERT' or not e.attribs:
            continue
        a = {x.dxf.tag: (x.dxf.text or '').strip() for x in e.attribs}
        dev = (a.get('DEVICE', '') or '').upper()
        if dev not in _METER_BLOCK_DEVICES:
            continue
        sym = _mk_sym(a.get('DEVICE', ''), a.get('DEVICE1', ''))
        circles = []
        labels = []
        try:
            for ve in e.virtual_entities():
                if ve.dxftype() == 'CIRCLE':
                    circles.append((ve.dxf.center.x, ve.dxf.center.y))
                elif ve.dxftype() == 'TEXT':
                    tx = (ve.dxf.text or '').strip()
                    if 1 <= len(tx) <= 2 and tx.upper() != 'WH':
                        labels.append((tx, ve.dxf.insert.x, ve.dxf.insert.y))
        except Exception:
            continue
        if len(circles) < 2:      # 内部端子円のないブロック(受変電WHM等)=非対象=回帰ゼロ
            continue
        for (cx, cy) in circles:
            lab = '?'
            if labels:
                bl = min(labels, key=lambda L: (L[1] - cx) ** 2 + (L[2] - cy) ** 2)
                lab = bl[0] + ('右' if cx > bl[1] else '左')
            c = comp_near((cx, cy), tol * 2.5)
            if c is not None:
                comp_dev[c].add(sym)
                comp_terms[c].add((sym, lab, round(cx, 1), round(cy, 1)))


def _build_components(path, tol=TOL, control_only=False):
    """規約どおり成分(union-find)を作り、成分→機器/端子(座標付き)を返す共通処理。
    戻り: dict(m, segs, find, comp_dev, comp_terms)
      comp_dev[c]   = set(機器記号)
      comp_terms[c] = set((機器, 端子名, x, y))  端子粒度＋座標
    control_only=True: 主回路導体(L_MAIN=太物)を配線層から除外し、制御(細物)の結線だけを辿る。
      スケルトン(E)を細物フィルタで辿る用途(太物のネットを混ぜて精度を落とさないため)。
    """
    m = DrawingModel(path)
    if control_only and 'L_MAIN' in m.wire_layers:
        m.wire_layers = m.wire_layers - {'L_MAIN'}
        m.segments = m._wire_segments()
    segs = [(p1, p2) for (p1, p2) in m.segments]
    dots = [(e.dxf.insert.x, e.dxf.insert.y) for e in m.msp
            if e.dxftype() == 'INSERT' and _is_cross_dot(e.dxf.name)]
    par = list(range(len(segs)))

    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a

    def uni(a, b):
        par[find(a)] = find(b)

    # ② 端点→端点 / 端点→線（T字・継続）。交差(内部×内部)は繋がない。
    for i, (p1, p2) in enumerate(segs):
        for j in range(i + 1, len(segs)):
            q1, q2 = segs[j]
            if min(_pt_seg(p1, q1, q2), _pt_seg(p2, q1, q2),
                   _pt_seg(q1, p1, p2), _pt_seg(q2, p1, p2)) < tol:
                uni(i, j)
    # ① 接続ドットのある交差だけ、そのドットを通る線を結ぶ
    for d in dots:
        through = [i for i, (a, b) in enumerate(segs) if _pt_seg(d, a, b) < tol]
        for k in range(1, len(through)):
            uni(through[0], through[k])

    comp_dev = collections.defaultdict(set)
    comp_terms = collections.defaultdict(set)

    def comp_near(p, t):
        best, bd = None, t
        for i, (a, b) in enumerate(segs):
            dd = _pt_seg(p, a, b)
            if dd < bd:
                bd, best = dd, i
        return find(best) if best is not None else None

    for t in m.terminals:
        c = comp_near((t.x, t.y), tol * 2.5)
        if c is not None:
            comp_dev[c].add(t.device)
            comp_terms[c].add((t.device, (t.name or '?'), round(t.x, 1), round(t.y, 1)))
    for (sym, x, y, box) in getattr(m, 'termblocks', []):
        c = comp_near((x, y), tol * 3.5)
        if c is not None:
            comp_dev[c].add('TB')
            comp_terms[c].add(('TB', sym.split('-', 1)[1] if '-' in sym else '?',
                               round(x, 1), round(y, 1)))
    _attach_devices_by_box(m, segs, find, comp_dev)
    _attach_connectors(m, segs, find, comp_dev)
    _attach_boxes(m, segs, find, comp_dev)
    _attach_main_terminals(m, segs, find, comp_terms, comp_dev)
    _attach_meter_block_terminals(m, segs, find, comp_terms, comp_dev, tol)
    return {'m': m, 'segs': segs, 'find': find,
            'comp_dev': comp_dev, 'comp_terms': comp_terms}


def _attach_main_terminals(m, segs, find, comp_terms, comp_dev, margin=45):
    """端子ピンを持たない機器（主回路のMCCB/接触器/サーマル/CT/AM等, terminal_db/cache）に、
    線が来ている側から標準端子名を割り当てる。役割(role)ごとに配置(side)を決める:
      side=top→box上辺(線側/1次)、bottom→下辺(負荷側)、through→上下両方(CT1次貫通)、
      その他(side/any/coil/meter/secondary)→box近傍の任意の線。
    単線図では1接続=3相ぶんの端子。ノード(comp)に (機器, 端子名) を追加。"""
    from . import terminal_fetch as _TF
    meta = {}
    for e in m.msp:
        if e.dxftype() != 'INSERT' or not e.attribs:
            continue
        a = {x.dxf.tag: (x.dxf.text or '').strip() for x in e.attribs}
        dev = a.get('DEVICE', '')
        if not dev:
            continue
        d1 = a.get('DEVICE1', '')
        sym = f"{dev}-{d1}" if d1 and d1 not in UNFILLED_DEVICE1 else dev
        meta[sym] = (a.get('PARTS', ''), a.get('TYPE', ''))
    pinned = {t.device for t in m.terminals}

    def _endpoints_in_box(x0, y0, x1, y1):
        out = []
        for i, (a, b) in enumerate(segs):
            for p in (a, b):
                if x0 - margin <= p[0] <= x1 + margin and y0 - margin <= p[1] <= y1 + margin:
                    out.append((p, find(i)))
        return out

    def comps_half(eps, ymid, upper):
        """box近傍の線端のうち、上半分(upper=True)/下半分 の成分集合。"""
        return {c for (p, c) in eps if (p[1] >= ymid) == upper}

    def comps_all(eps):
        return {c for (p, c) in eps}

    seen = set()
    for dv in m.devices:
        if dv.sym in seen:
            continue
        seen.add(dv.sym)
        pt, ty = meta.get(dv.sym, ('', ''))
        try:
            defn = _TF.resolve(pt, ty, None)
        except Exception:
            defn = _TDB.resolve(pt, ty)
        if not defn or not defn.get('terminals'):
            continue
        x0, y0, x1, y1 = (min(dv.box[0], dv.box[2]), min(dv.box[1], dv.box[3]),
                          max(dv.box[0], dv.box[2]), max(dv.box[1], dv.box[3]))
        cx = (x0 + x1) / 2
        ymid = (y0 + y1) / 2
        eps = _endpoints_in_box(x0, y0, x1, y1)
        # 横向き図記号(左右に端子)判定: 端点のxの広がり>yの広がり なら横向き。
        # CP等の2P小ブレーカは単線横向き(左=線側/右=負荷側)で描かれることがある。
        exs = [p[0] for (p, _c) in eps]
        eys = [p[1] for (p, _c) in eps]
        horiz = bool(exs) and (max(exs) - min(exs)) > (max(eys) - min(eys))

        def comps_half_x(upper):
            return {c for (p, c) in eps if (p[0] >= cx) == upper}
        # 型式(TYPE)に極数(2P/3P等)があれば、相端子(names_3p)をその極数に切り詰める。
        # 例: CP30-2P→線側[1,3]/負荷側[2,4]、CP30-3P→[1,3,5]/[2,4,6]。MCCBの2P品も正確化。
        _pm = re.search(r'(\d)\s*P', ty or '')
        _npole = int(_pm.group(1)) if _pm else defn.get('poles')
        for t in defn.get('terminals', []):
            names = t.get('names_3p') or t.get('names') or []
            if not names:
                continue
            if _npole and t.get('names_3p') and len(names) > _npole:
                names = names[:_npole]           # 極数ぶんに制限(過剰な相端子を出さない)
            side = t.get('side', '')
            # line/load は図記号の向きに追従: 縦向き=上(line)/下(load)、横向き=左(line)/右(load)。
            if side in ('top', 'line') and horiz:
                comps, ey = comps_half_x(False), ymid      # 横向きの線側=左
            elif side in ('bottom', 'load') and horiz:
                comps, ey = comps_half_x(True), ymid       # 横向きの負荷側=右
            elif side in ('top', 'line'):
                comps, ey = comps_half(eps, ymid, True), y1
            elif side in ('bottom', 'load'):
                comps, ey = comps_half(eps, ymid, False), y0
            elif side == 'through':
                comps, ey = comps_all(eps), ymid
            else:
                comps, ey = comps_all(eps), ymid
            for c in comps:
                comp_dev[c].add(dv.sym)
                for nm in names:
                    comp_terms[c].add((dv.sym, nm, round(cx, 1), round(ey, 1)))


# 銘板/属性ブロック（端子座標を持たない凡例）の機器を拾うための命名規則。
#   CP305 や DI/TOT1 等は LZ_MEISHOU(銘板)/LZ_ZOKUSEI(属性) ブロックで、端子リード
#   (TB/TERMINAL/POINT)が無いため幾何トレースでは号線に結べない。これらは実機器なので、
#   手本(ハーネス工程)で全製番一致を確認した決定論的規則で「図面に実在する既存号線」にのみ付与する。
#   ◎誤答ゼロ: 新規号線は作らない。規則に合致し かつ その号線が既にトレースされている場合だけ結ぶ。
_LEGEND_BLOCK_PREFIX = ('LZ_MEISHOU', 'LZ_ZOKUSEI')


def _legend_target_gousen(dev, d1, node_keys):
    """銘板/属性機器の付与先号線を、既存号線(node_keys)の中から規則で返す。
    規則(手本で検証済み):
      CP{n}(制御電源)   → {n}R,{n}S,F{n}R,F{n}S
      CP-RM (CPRM)      → RMR,RMR1,RMS,RMS1
      DI/TOT{p}(属性)   → {p}DI<n>(+含む), RMR1,RMS1
    """
    dev = (dev or '').strip()
    d1 = (d1 or '').strip()
    if dev == 'CP' and d1.isdigit():
        return {f'{d1}R', f'{d1}S', f'F{d1}R', f'F{d1}S'} & node_keys
    if dev == 'CP' and d1 in ('RM', 'ＲＭ'):
        return {'RMR', 'RMR1', 'RMS', 'RMS1'} & node_keys
    if dev == 'DI/TOT' and d1.isdigit():
        pat = re.compile(rf'^{re.escape(d1)}DI\d')
        cand = {g for g in node_keys if pat.match(str(g))}
        return cand | ({'RMR1', 'RMS1'} & node_keys)
    return set()


def _attach_legend_devices(m, nodes):
    """端子座標を持たない銘板/属性ブロックの機器を、規則で既存号線ノードへ付与する。
    新規号線は作らない（◎誤答ゼロ）。cmp/製品は nd['members'] を使うため members にも足す。"""
    node_keys = set(nodes.keys())
    for e in m.msp:
        if e.dxftype() != 'INSERT' or not e.attribs:
            continue
        if not str(e.dxf.name).startswith(_LEGEND_BLOCK_PREFIX):
            continue
        a = {at.dxf.tag: at.dxf.text for at in e.attribs}
        dev = (a.get('DEVICE', '') or '').strip()
        d1 = (a.get('DEVICE1', '') or '').strip()
        # SKIP_DEVICES は見ない（'CP' は従来コネクタ扱いで除外されるが、ここでは
        # LZ_MEISHOU/LZ_ZOKUSEI 凡例ブロックに限定し、規則に合致した時だけ付ける）。
        targets = _legend_target_gousen(dev, d1, node_keys)
        if not targets:
            continue
        sym = _mk_sym(dev, d1)
        ins = e.dxf.insert
        bx, by = round(ins.x, 1), round(ins.y, 1)
        for g in targets:
            nd = nodes[g]
            nd['devices'].add(sym)
            nd['members'].add((sym, '', bx, by))


# VS 電圧計切替スイッチ(富士 BHN-V, 3φ3W)の端子は、接続号線の末尾(相)で決定的に決まる。
# 手本(5-12043)で確認: 号線 {k}R1→端子1, {k}S1→5, {k}T1→7, {k}V1→6, {k}V2→8。
# 図記号は2点しか描かれず幾何では割付不能だが、社内規約(号線末尾)で決定的に割り付けできる。
# ◎誤答ゼロ: 規約に合致した号線が既にトレース済みの時だけ付与(新規号線は作らない)。
_VS_PHASE_TERM = {'R1': '1', 'S1': '5', 'T1': '7', 'V1': '6', 'V2': '8'}


def _attach_wl_lamp(m, nodes):
    """WL(表示灯)を、WL-k の号線 {k}R1(R相)・{k}S1(S相)に付与する。
    表示灯の端子は無番号のリード(手本=空欄/"-")なので端子は空で付与(機能=表示灯リード)。
    手本(1-12188-117, 5-12043)で WL-k が号線 kR1/kS1 に繋がることを確認。号線が既に
    トレース済みの時だけ付与(新規号線は作らない＝◎誤答ゼロ)。"""
    node_keys = set(nodes.keys())
    for e in m.msp:
        if e.dxftype() != 'INSERT' or not e.attribs:
            continue
        a = {at.dxf.tag: (at.dxf.text or '').strip() for at in e.attribs}
        if a.get('DEVICE', '') != 'WL':
            continue
        k = (a.get('DEVICE1', '') or '').strip()
        if not k:
            continue
        sym = _mk_sym('WL', k)
        try:
            bx, by = round(e.dxf.insert.x, 1), round(e.dxf.insert.y, 1)
        except Exception:
            bx, by = 0.0, 0.0
        for suf in ('R1', 'S1'):
            g = f'{k}{suf}'
            if g in node_keys:
                nd = nodes[g]
                nd['devices'].add(sym)
                nd['members'].add((sym, '', bx, by))


def _attach_vs_switch(m, nodes):
    """VS(電圧計切替SW)を、VS-k の号線 {k}R1/S1/T1/V1/V2 に規約端子で付与する。"""
    node_keys = set(nodes.keys())
    for e in m.msp:
        if e.dxftype() != 'INSERT' or not e.attribs:
            continue
        a = {at.dxf.tag: (at.dxf.text or '').strip() for at in e.attribs}
        if a.get('DEVICE', '') != 'VS':
            continue
        k = (a.get('DEVICE1', '') or '').strip()
        if not k:
            continue
        sym = _mk_sym('VS', k)
        try:
            bx, by = round(e.dxf.insert.x, 1), round(e.dxf.insert.y, 1)
        except Exception:
            bx, by = 0.0, 0.0
        for suf, term in _VS_PHASE_TERM.items():
            g = f'{k}{suf}'
            if g in node_keys:
                nd = nodes[g]
                nd['devices'].add(sym)
                nd['members'].add((sym, term, bx, by))


def _attach_tb_annot(m, nodes, segs, find, gousen_comps):
    """シーケンス図の端子行き先注記『数字＋(TBn)』を、その位置に配線が届く号線の行き先TBとして
    号線ノードに付ける(5-21071 MCDT1 の 13(TB2)/1(TB3) 等)。注記＝設計が明記した行き先＝推測ゼロ。
    注記(数字)と(TBn)が縦に隣接する対を読み、中点の最寄り成分→その号線に TB-台:番号 を追加する。"""
    comp2g = {}
    for g, comps in gousen_comps.items():
        for c in comps:
            comp2g.setdefault(c, g)
    texts = []
    for e in m.msp:
        if e.dxftype() not in ('TEXT', 'MTEXT'):
            continue
        try:
            x, y = e.dxf.insert.x, e.dxf.insert.y
        except Exception:
            continue
        t = (e.dxf.text if e.dxftype() == 'TEXT' else e.text).strip()
        if t:
            texts.append((x, y, t))
    tbs = [(x, y, re.match(r'^\(TB(\w+)\)$', t).group(1)) for (x, y, t) in texts
           if re.match(r'^\(TB\w+\)$', t)]
    nums = [(x, y, t) for (x, y, t) in texts if re.fullmatch(r'\d+', t)]
    # 所属機器テキスト(MCDTn 等)。(TBn)ラベルの最寄りを端子台の所属機器として接頭する。
    owners = [(x, y, m.group(1), m.group(2)) for (x, y, t) in texts
              if (m := _TB_OWNER_RE.match(t))]

    def _tb_dev(dai, tx, ty):
        """端子台ラベル(TBn)の所属機器を接頭した端子名を返す。近傍に所属機器が無ければ 'TB-{台}'。"""
        if _TB_ANNOT_OWNER and owners:
            best = None
            for (ox, oy, base, onum) in owners:
                d = math.hypot(ox - tx, oy - ty)
                if d <= _TB_OWNER_MAXDIST and (best is None or d < best[0]):
                    best = (d, base, onum)
            if best is not None:
                return f'{best[1]}{best[2]}-TB{dai}'
        return f'TB-{dai}'

    def comp_near_g(p, tolv):
        # 注記位置の最寄り『号線に紐づく成分』を返す(笱外形成分でなく配線成分を拾う)。
        best, bd = None, tolv
        for i, (a, b) in enumerate(segs):
            cc = find(i)
            if cc not in comp2g:
                continue
            d = _pt_seg(p, a, b)
            if d < bd:
                bd, best = d, cc
        return best
    def _attach(dev, num, px, py):
        c = comp_near_g((px, py), TOL * 5)
        if c is None:
            return
        g = comp2g.get(c)
        if g is None:
            return
        nd = nodes.get(g)
        if nd is None:
            return
        nd['members'].add((dev, num, round(px, 1), round(py, 1)))
        nd['devices'].add(dev)

    if _TB_ANNOT_NEAREST:
        # 各数字を『同バンド(|dy|<45)の最寄り(TBn)』へ割付。1つの(TBn)が複数端子の中央に
        # 置かれる図面でも両脇の数字を取りこぼさない。号線番号(3桁の配線名)は端子注記でない
        # ため除外(gousen名と一致する数字は配線名=スキップ)。xは観測最大130→上限140で限定。
        gset = set(comp2g.values())
        for (nx, ny, num) in nums:
            if num in gset:
                continue
            best = None
            for (tx, ty, dai) in tbs:
                if abs(ny - ty) < 45 and abs(nx - tx) < 140:
                    dx = abs(nx - tx)
                    if best is None or dx < best[0]:
                        best = (dx, tx, ty, dai)
            if best is None:
                continue
            _, tx, ty, dai = best
            _attach(_tb_dev(dai, tx, ty), num, (tx + nx) / 2.0, (ty + ny) / 2.0)
    else:
        for (tx, ty, dai) in tbs:
            best = None
            for (nx, ny, nt) in nums:
                if abs(nx - tx) < 12 and abs(ny - ty) < 45:
                    dd = abs(ny - ty)
                    if best is None or dd < best[0]:
                        best = (dd, nt, nx, ny)
            if best is None:
                continue
            _, num, nx, ny = best
            _attach(_tb_dev(dai, tx, ty), num, (tx + nx) / 2.0, (ty + ny) / 2.0)


def trace_nodes(path, tol=TOL):
    """1シートを端子粒度で辿り、号線→ノード情報 を返す（§3.1 出力用）。
    戻り: {号線: {'kind': 'ctrl'|'main', 'members': set((機器, 端子名, x, y)),
                  'devices': set(機器)}}
    母線メンバー・端子座標付き。"""
    c = _build_components(path, tol)
    m, segs, find = c['m'], c['segs'], c['find']
    comp_dev, comp_terms = c['comp_dev'], c['comp_terms']
    kind_of = {v: k for (v, x, y), k in zip(m.senban, m.senban_kind)}
    nodes = {}
    for g, comps in _assign_gousen(m, segs, find).items():
        nd = nodes.setdefault(g, {'kind': kind_of.get(g, 'ctrl'),
                                  'members': set(), 'devices': set()})
        for comp in comps:
            nd['members'] |= comp_terms.get(comp, set())
            nd['devices'] |= comp_dev.get(comp, set())
    # 母線（長い L_MAIN 線）メンバーを端子粒度で追加。母線は bus_members が権威:
    # レール線上に“終端”する端子だけを採る。_assign_gousen の最近傍推定はレール端
    # （号線ラベルがレール手前のリードインに置かれる）で隣接回路を誤って拾う
    # （例: 101R/102R に本来 RC1 の 3-LT1 が混ざる）ため、母線名は bus で上書きする。
    bus_terms = _bus_members(m, segs, find, comp_dev, tol, _bus_comp_terms(comp_terms))
    for g, mem in bus_terms.items():
        nd = nodes.setdefault(g, {'kind': 'ctrl', 'members': set(), 'devices': set()})
        nd['members'] = set(mem)
        nd['devices'] = {d for (d, t, x, y) in mem}
    # 主回路ノード: 号線ラベルの無い成分でも、機器2つ以上なら結線ノードとして出力する。
    #   主回路(単線図)は相(SOU)で相ごとに1点しかラベルが無く、機器間セグメントは無名。
    #   これらを 'M@<id>' で拾うと、幾何的に取れているフィーダ節点が欠落しない。
    labeled = set()
    for comps in _assign_gousen(m, segs, find).values():
        labeled |= set(comps)
    for comp, devs in comp_dev.items():
        real = [d for d in devs if d != 'TB' and not str(d).startswith('BOX@')]
        mem = comp_terms.get(comp, set())
        # 機器2つ以上、または 端子名の付いた端点が2つ以上（主端子割当で端点は確定）なら出力。
        if comp in labeled or (len(real) < 2 and len(mem) < 2):
            continue
        g = f"M@{comp}"
        nodes[g] = {'kind': 'main', 'members': set(mem), 'devices': set(devs)}
    # 銘板/属性ブロック(端子座標なしの実機器: CP制御電源・DI/TOTリモートI/O 等)を
    # 規則で既存号線に付与（新規号線は作らない＝◎誤答ゼロ）。
    if _EXP_TB_ANNOT_TRACER:
        _attach_tb_annot(m, nodes, segs, find, _assign_gousen(m, segs, find))
    _attach_legend_devices(m, nodes)
    _attach_vs_switch(m, nodes)
    _attach_wl_lamp(m, nodes)
    return nodes


def _bus_comp_terms(comp_terms):
    """comp_terms((dev,term,x,y)) を母線用の座標付きマップとして返す（そのまま利用）。"""
    return comp_terms


def trace(path, tol=TOL, want_terms=False):
    """1シートを規約どおり辿り、号線→機器集合 を返す。
    want_terms=True のときは (号線→機器集合, 母線→[(機器,端子)]) のタプルを返す。"""
    c = _build_components(path, tol)
    m, segs, find = c['m'], c['segs'], c['find']
    comp_dev, comp_terms = c['comp_dev'], c['comp_terms']

    # 号線ラベル → 成分（向き一致で誤associate防止） → 機器集合
    out = collections.defaultdict(set)
    for g, comps in _assign_gousen(m, segs, find).items():
        for c2 in comps:
            out[g] |= comp_dev.get(c2, set())
    # 母線（長い L_MAIN 線）に繋がる機器を母線号線ノードに追加
    for g, devs in _bus_members(m, segs, find, comp_dev, tol).items():
        out[g] |= devs
    if want_terms:
        bus4 = _bus_members(m, segs, find, comp_dev, tol, comp_terms)
        bus2 = {g: {(d, t) for (d, t, x, y) in mem} for g, mem in bus4.items()}
        return dict(out), bus2
    return dict(out)


def trace_seiban(paths, tol=TOL):
    """複数シートを号線でマージ。戻り {号線: set(機器 or 'TB')}"""
    merged = collections.defaultdict(set)
    for p in paths:
        for g, devs in trace(p, tol=tol).items():
            merged[g] |= devs
    return dict(merged)


def trace_detail(path, tol=TOL, gap_max=95):
    """号線ごとに 結線機器 と『近接ギャップの相手候補』を返す。
    近接ギャップ = 線の端点の近く(安全許容 tol 超〜gap_max)に、まだ繋がっていない機器端子がある
    （＝わずかに届いていないだけで、ほぼ接続）。戻り: {号線: {'devices':set, 'suggest':[(機器:端子, gap)]}}
    """
    m = DrawingModel(path)
    segs = [(p1, p2) for (p1, p2) in m.segments]
    dots = [(e.dxf.insert.x, e.dxf.insert.y) for e in m.msp
            if e.dxftype() == 'INSERT' and _is_cross_dot(e.dxf.name)]
    par = list(range(len(segs)))

    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a

    def uni(a, b):
        par[find(a)] = find(b)

    for i, (p1, p2) in enumerate(segs):
        for j in range(i + 1, len(segs)):
            q1, q2 = segs[j]
            if min(_pt_seg(p1, q1, q2), _pt_seg(p2, q1, q2),
                   _pt_seg(q1, p1, p2), _pt_seg(q2, p1, p2)) < tol:
                uni(i, j)
    for d in dots:
        thr = [i for i, (a, b) in enumerate(segs) if _pt_seg(d, a, b) < tol]
        for k in range(1, len(thr)):
            uni(thr[0], thr[k])

    comp_dev = collections.defaultdict(set)
    comp_pts = collections.defaultdict(list)
    for i, (p1, p2) in enumerate(segs):
        comp_pts[find(i)] += [p1, p2]

    def comp_near(p, t):
        best, bd = None, t
        for i, (a, b) in enumerate(segs):
            dd = _pt_seg(p, a, b)
            if dd < bd:
                bd, best = dd, i
        return find(best) if best is not None else None

    for t in m.terminals:
        c = comp_near((t.x, t.y), tol * 2.5)
        if c is not None:
            comp_dev[c].add(t.device)
    for (sym, x, y, box) in getattr(m, 'termblocks', []):
        c = comp_near((x, y), tol * 3.5)
        if c is not None:
            comp_dev[c].add('TB')
    _attach_devices_by_box(m, segs, find, comp_dev)
    _attach_connectors(m, segs, find, comp_dev)
    _attach_boxes(m, segs, find, comp_dev)

    # 近接ギャップ候補: 各成分の端点近く(tol〜gap_max)に、成分外の機器端子があるか
    comp_suggest = collections.defaultdict(list)
    for comp, pts in comp_pts.items():
        own = comp_dev.get(comp, set())
        seen = set()
        for p in pts:
            best = None
            bd = gap_max
            for t in m.terminals:
                if t.device in own:
                    continue
                dd = math.hypot(p[0] - t.x, p[1] - t.y)
                if tol < dd < bd:
                    bd, best = dd, t
            if best is not None:
                key = best.device + (':' + best.name if best.name and best.name != '?' else '')
                if key not in seen:
                    seen.add(key)
                    comp_suggest[comp].append((key, round(bd, 1)))

    out = {}
    for g, comps in _assign_gousen(m, segs, find).items():
        d = out.setdefault(g, {'devices': set(), 'suggest': []})
        for c in comps:
            d['devices'] |= comp_dev.get(c, set())
            d['suggest'] += comp_suggest.get(c, [])
    # 母線（長い L_MAIN 線）に繋がる機器を母線号線ノードに追加（要確認→自動確定化）
    for g, devs in _bus_members(m, segs, find, comp_dev, tol).items():
        d = out.setdefault(g, {'devices': set(), 'suggest': []})
        d['devices'] |= devs
    return out


def trace_seiban_detail(paths, tol=TOL):
    merged = {}
    for p in paths:
        for g, d in trace_detail(p, tol=tol).items():
            m = merged.setdefault(g, {'devices': set(), 'suggest': []})
            m['devices'] |= d['devices']
            m['suggest'] += d['suggest']
    # suggest を距離順・重複除去
    for g, d in merged.items():
        seen = set()
        uniq = []
        for key, gap in sorted(d['suggest'], key=lambda x: x[1]):
            if key in seen:
                continue
            seen.add(key)
            uniq.append((key, gap))
        d['suggest'] = uniq[:3]
    return merged


def is_formed(devs):
    """結線済判定: 非TB機器2つ以上、または 機器1つ＋端子台(device→TB の1本)。"""
    nd = {d for d in devs if d != 'TB'}
    return len(nd) >= 2 or (len(nd) >= 1 and 'TB' in devs)
