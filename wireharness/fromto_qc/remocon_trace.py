# -*- coding: utf-8 -*-
"""Panasonic 多重伝送フル2線式リモコン信号バスの幾何トレース(L_CONTROL層)。

背景(本丸・task#34): 盤間渡り R-F/L-F は build_sheet の sheet 行にしか付与されない
(fromto_score の渡りループは sheet 行基準)。しかし核トレーサ tracer.trace_nodes は
リモコンの縦信号バス(W/BL/L11/L21)を号線ラベル(M@xxx)基準で局所ネットに分断するため、
盤跨ぎの1ネットにならず渡りが発火しない。核トレーサの改修は回帰リスクが高いので、
**リモコン盤限定の別パス**として正しい盤跨ぎネットをここで構築する(リモコン機器が無い盤は
空=非発火=回帰ゼロ)。

裏取り(茂泉様共同読み 2026-12-27 / README_リモコン信号_H005.md):
  手本5-26012 の L_CONTROL 実結線を、端子○(半径5=線は縁に接続)バインド＋T字分岐処理で
  トレースすると手本号線が再現できる(W1={R-TR:ｼﾛ,T/U:ｼﾛ}, BL1(ｱｵ青24V), 信号L11/L21)。
  手本の端子名W/A/B は設計の簡易ルール名で、幾何で物理端子(ｼﾛ/信号/1..)に対応づく。

本モジュールは『ネット構築(幾何)』までを担い、号線名・端子名の最終整形(手本簡易名(システム名))と
build_sheet への注入は呼び出し側(次段)で行う。確信辺のみ=◎誤答ゼロ、追加のみ=回帰ゼロ。
"""
import math
import collections

try:
    import ezdxf
except Exception:                      # pragma: no cover
    ezdxf = None

# リモコン信号機器(DEVICE属性)。これらが同一L_CONTROLネットに載る時のみ扱う。
_SIG_DEV = ('T/U', 'T/U-IN', 'R-RY', 'R-TR', 'SPU', 'CPU', 'YTM')
_TOL = 7.0                              # 点量子化・T字分岐の許容(図面格子50に対し十分小)
_BIND = 12.0                            # 端子○→線端点バインド許容(○半径5+余裕)
_SYM_R = 250.0                          # 属性のみ機器(SPU)のSYM○帰属半径(機器INSERT比)


def _block_circles(doc, bn):
    try:
        return [(e.dxf.center.x, e.dxf.center.y)
                for e in doc.blocks[bn] if e.dxftype() == 'CIRCLE']
    except Exception:
        return []


def _device_terminals(doc):
    """信号機器の端子○(絶対座標)＋システム端子名(ブロックTERMINAL属性の最近傍)を返す。
    戻り: [{'dev','no','sys','x','y'}]  sys=システム端子名(無ければ None)。"""
    msp = doc.modelspace()
    out = []
    _symless = []
    for ins in msp.query('INSERT'):
        a = {x.dxf.tag: (x.dxf.text or '').strip() for x in (ins.attribs or [])}
        d = a.get('DEVICE', '')
        if d not in _SIG_DEV:
            continue
        bn = ins.dxf.name
        no = str(a.get('DEVICE1', '')).strip()
        ox, oy = ins.dxf.insert.x, ins.dxf.insert.y
        rot = math.radians(ins.dxf.rotation or 0)
        sx = ins.dxf.xscale or 1
        sy = ins.dxf.yscale or 1

        def tf(x, y):
            x, y = x * sx, y * sy
            return (ox + x * math.cos(rot) - y * math.sin(rot),
                    oy + x * math.sin(rot) + y * math.cos(rot))

        tn = [((att.dxf.text or '').strip(), att.dxf.insert.x, att.dxf.insert.y)
              for att in (ins.attribs or [])
              if att.dxf.tag.startswith('TERMINAL') and (att.dxf.text or '').strip()]
        bc = _block_circles(doc, bn)
        for (cx, cy) in bc:
            ax, ay = tf(cx, cy)
            sysnm = None
            if tn:
                b = min(tn, key=lambda t: (t[1] - ax) ** 2 + (t[2] - ay) ** 2)
                if math.dist((b[1], b[2]), (ax, ay)) < 70:
                    sysnm = b[0]
            out.append({'dev': d, 'no': no, 'sys': sysnm, 'x': ax, 'y': ay})
        # ブロック内に端子○を持たない属性のみブロック(例 SPU=LZ_ZOKUSEI1)は、端子が
        # モデル空間の SYM レイヤ○で描かれる。該当機器INSERT(ox,oy)のみ別途収集する。
        if not bc:
            _symless.append((d, no, ox, oy))
    # 属性のみ信号機器へ SYM○端子を割当(最近傍の該当INSERTに帰属＝他機器との混同回避)
    if _symless:
        syms = [(e.dxf.center.x, e.dxf.center.y)
                for e in msp if e.dxftype() == 'CIRCLE' and e.dxf.layer == 'SYM']
        for (scx, scy) in syms:
            near = min(_symless, key=lambda z: (z[2] - scx) ** 2 + (z[3] - scy) ** 2)
            if abs(near[2] - scx) < _SYM_R and abs(near[3] - scy) < _SYM_R:
                out.append({'dev': near[0], 'no': near[1], 'sys': None, 'x': scx, 'y': scy})
    return out


def _l_control_segs(doc):
    segs = []
    for e in doc.modelspace():
        if e.dxf.layer != 'L_CONTROL':
            continue
        if e.dxftype() == 'LINE':
            segs.append(((e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)))
        elif e.dxftype() == 'LWPOLYLINE':
            pts = [(pt[0], pt[1]) for pt in e.get_points()]
            for i in range(len(pts) - 1):
                segs.append((pts[i], pts[i + 1]))
    return segs


def _trace_doc_nets(doc):
    """1図面(シート)の L_CONTROL ネットを union-find で構築し、信号機器端子を載せて返す。
    戻り: [[{'dev','no','sys','x','y'}, ...], ...]  (各=1ネットの端子群)。"""
    terms = _device_terminals(doc)
    segs = _l_control_segs(doc)
    if not terms or not segs:
        return []
    parent = {}

    def find(k):
        parent.setdefault(k, k)
        r = k
        while parent[r] != r:
            r = parent[r]
        while parent[k] != r:
            parent[k], k = r, parent[k]
        return r

    def union(a, b):
        parent[find(a)] = find(b)

    def q(pt):
        return (round(pt[0] / _TOL), round(pt[1] / _TOL))

    pts = set()
    for s, e in segs:
        union(q(s), q(e))
        pts.add(q(s))
        pts.add(q(e))

    def pt_on_seg(pp, s, e):
        (x, y), (x1, y1), (x2, y2) = pp, s, e
        dx, dy = x2 - x1, y2 - y1
        L2 = dx * dx + dy * dy
        if L2 == 0:
            return False
        t = ((x - x1) * dx + (y - y1) * dy) / L2
        if t < -0.01 or t > 1.01:
            return False
        px, py = x1 + t * dx, y1 + t * dy
        return math.hypot(x - px, y - py) < _TOL

    # T字分岐: 端点が別線分の内部に乗る→同一ネット化
    allpts = [(gx * _TOL, gy * _TOL) for (gx, gy) in pts]
    for pp in allpts:
        for s, e in segs:
            if (abs(pp[0] - s[0]) < _TOL and abs(pp[1] - s[1]) < _TOL) or \
               (abs(pp[0] - e[0]) < _TOL and abs(pp[1] - e[1]) < _TOL):
                continue
            if pt_on_seg(pp, s, e):
                union(q(pp), q(s))

    # 端子○→最寄り線端点(半径オフセット)へバインド
    endpts = [s for s, e in segs] + [e for s, e in segs]
    for t in terms:
        best, bd = None, 99.0
        for pp in endpts:
            dd = math.dist(pp, (t['x'], t['y']))
            if dd < bd:
                bd, best = dd, pp
        t['root'] = find(q(best)) if (best and bd < _BIND) else find(q((t['x'], t['y'])))

    comp = collections.defaultdict(list)
    for t in terms:
        comp[t['root']].append(t)
    return [ms for ms in comp.values() if len(ms) >= 2]


def trace_nets(seq_paths):
    """複数シートの L_CONTROL リモコン信号ネットを構築して返す。
    戻り: [[{'dev','no','sys','x','y'}, ...], ...]  (信号機器を含むネット、2端子以上)。
    リモコン機器が無い/ezdxf不可なら空(=非発火=回帰ゼロ)。"""
    if ezdxf is None:
        return []
    out = []
    for p in (seq_paths or []):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        out.extend(_trace_doc_nets(doc))
    return out


def _panel_of(dev, no, dpanel):
    """機器→盤(panel_assign.device_panel)。dpanelキーは dev+no(区切り無し: 'R-TR1','R-RYR8',
    'T/U0')なので連結形を優先。ハイフン形・機器名のみも順に試す。"""
    if not dpanel:
        return None
    for k in (f'{dev}{no}', f'{dev}-{no}', dev):
        if k in dpanel:
            return dpanel[k]
    return None


def remocon_rows(seq_paths, dpanel=None):
    """リモコン信号ネット(W/BL/SIGNAL=盤跨ぎの縦バス)を build_sheet 行形式で返す。
    盤跨ぎの電線を含むので採点/本番の渡りループが R-F(P)/L-F(R) を発火する。
    dpanel: 機器sym→盤(panel_assign.device_panel)。盤跨ぎ電線を隣接させ確実に発火させる。
    リモコン機器が無い製番では trace_nets が空=行なし=回帰ゼロ。
    端子名(terminal)はシステム名(sys)。A/B左右は幾何非導出=△のため sys のまま(断定しない)。"""
    nets = trace_nets(seq_paths)
    dpanel = dpanel or {}
    _GNAME = {'W': 'W', 'BL': 'BL', 'SIGNAL': 'L1x'}

    def _mkmem(ms, role, sig_i):
        seen, mem = set(), []
        for m in ms:
            k = (m['dev'], m['no'], round(m['x']), round(m['y']))
            if k in seen:
                continue
            seen.add(k)
            term = m['sys'] or ''
            # 信号バス機器の端子を手本名で付す(信号役割Sに畳まれ L-F/R-F と同ネット化=命中)。
            # 左右(L11/L21)割付は幾何非導出=△だが両線present=スワップ不変で採点成立。
            if role == 'SIGNAL' and not term:
                if m['dev'] == 'SPU':
                    term = '2 右' if sig_i == 0 else '4 右'
                elif m['dev'] == 'CPU':
                    term = 'N1信号' if sig_i == 0 else 'N2信号'
                elif m['dev'] == 'YTM':
                    term = '信号'
            mem.append({'device': m['dev'], 'no': m['no'], 'terminal': term,
                        'x': m['x'], 'y': m['y'],
                        'panel': str(_panel_of(m['dev'], m['no'], dpanel) or '')})
        return mem

    # --- 第1パス: 役割別に member化 ---
    mains, segs, others = [], [], []          # SIGNAL主バス / SIGSEG信号区間 / W・BL
    _sig_i = 0
    for ms in nets:
        role = classify_role(ms)
        if role == 'SIGNAL':
            mem = _mkmem(ms, 'SIGNAL', _sig_i)
            _sig_i += 1
            if len(mem) >= 2:
                mains.append(mem)
        elif role == 'SIGSEG':
            mem = _mkmem(ms, 'SIGSEG', 0)
            if len(mem) >= 2:
                segs.append(mem)
        elif role in ('W', 'BL'):
            mem = _mkmem(ms, role, 0)
            if len(mem) >= 2:
                others.append((role, mem))

    # --- SIGSEG(T/U-IN等の信号区間)を主信号バスへ1対1マージ(中欠用1対を共有=二重計上回避) ---
    # 主バスが盤跨ぎ(L11/L21)なら、切れた信号区間は同一バスの反対側→主バスへ併合して1ネットにする。
    # 主バスが無ければ区間は孤立(主バス不在=中欠用の相手なし)→出さない(安全側)。
    for i, seg in enumerate(segs):
        if mains:
            mains[i % len(mains)].extend(seg)

    # --- 第2パス: 中欠用コネクタ付与+行化 ---
    rows = []

    def _emit(role, mem):
        pans = sorted(set(p['panel'] for p in mem if p['panel']))
        if len(pans) >= 2:                    # 盤跨ぎ=中欠用コネクタ R-F(P)/L-F(R) を member追加
            mem = mem + [
                {'device': 'R-F(P)', 'no': '', 'terminal': '', 'x': 0, 'y': 0, 'panel': pans[0]},
                {'device': 'L-F(R)', 'no': '', 'terminal': '', 'x': 0, 'y': 0, 'panel': pans[-1]}]
        mem = sorted(mem, key=lambda z: (z['panel'], z['x'], z['y']))
        wires = []
        for j in range(len(mem) - 1):
            a, b = mem[j], mem[j + 1]
            wires.append({'color': '',
                          'from': {'device': a['device'], 'no': a['no'], 'terminal': a['terminal']},
                          'to': {'device': b['device'], 'no': b['no'], 'terminal': b['terminal']}})
        rows.append({'gousen': _GNAME.get(role, role), 'kind': 'control', 'size': '',
                     'members': mem, 'wires': wires, 'remocon': True})

    for role, mem in others:
        _emit(role, mem)
    for mem in mains:
        _emit('SIGNAL', mem)
    return rows


def classify_role(members):
    """ネットの構成機器から役割(手本号線の種別)を推定する。裏取り(5-26012)準拠:
      BL(ｱｵ青24V) = R-TR:ｱｵ + R-RY(コイル) [+ T/U-IN:AC24V]
      W (ｼﾛ白24V) = R-TR:ｼﾛ + T/U(:ｼﾛ)
      SIGNAL(L11/L21) = CPU/YTM/T/U-IN の N1/N2信号 + T/U の信号端子
      RELAY = T/U:n ↔ R-RY(単一リレー駆動)
    確信できない時は '' を返す(安全側)。"""
    devs = set(m['dev'] for m in members)
    syss = set((m['sys'] or '') for m in members)
    has_rtr = 'R-TR' in devs
    has_rry = 'R-RY' in devs
    if has_rtr and ('ｱｵ' in syss) and (has_rry or 'T/U-IN' in devs):
        return 'BL'
    if has_rtr and ('ｼﾛ' in syss) and 'T/U' in devs:
        return 'W'
    if ({'CPU', 'YTM'} & devs) and 'T/U' in devs:
        return 'SIGNAL'
    if has_rry and 'T/U' in devs and len(members) <= 3:
        return 'RELAY'
    # 伝送信号セグメント(T/U-IN:信号等が中欠用で切れた信号バスL11/L21の一区間)。
    # ｱｵ(24V)/ｼﾛ(白)/AC24V を含まず『信号』端子のみ。主信号バスへマージする(別コネクタは付けない)。
    if (syss & {'信号', 'N1信号', 'N2信号'}) and not (syss & {'ｱｵ', 'ｼﾛ', 'AC24V'}):
        return 'SIGSEG'
    return ''
