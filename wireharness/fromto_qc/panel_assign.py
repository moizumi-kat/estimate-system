# -*- coding: utf-8 -*-
"""機器 → 盤(物理キャビネット)の帰属を確実に把握する仕組み(茂泉様指示・task#35)。

狙い: 機器を拾った時点でその機器の『盤帰属』をデータとして持たせる。後から曖昧に
再計算する _dev_panel_map(最初に現れたシート番号)でなく、内部配置図(D00x/G00x)の
板金箱(物理盤)に機器を幾何帰属させる。配置図に番号付きで置かれない機器(分電盤の分岐
遮断器等)は、接続先TB(配置図の箱内に在る)の盤から継承する。

盤の識別: 内部配置図で機器X座標を帯(列盤=板金箱)にクラスタし、各帯に在るTB名の
『盤桁』(TB<盤><ストリップ> の先頭桁、例 TB11/TB12→盤1、TB21→盤2)で正準な盤IDを付ける。
TB名が盤を符号化するのは設計規約(circ2tb/台番号と同根)。x帯だけだと列盤が過分割
(セクション)され得るので、同一盤桁の帯は1盤に束ねる。

これで (a)集合警報グループ化=盤ごと (b)TBの盤内まとめ を正しく出せる。
"""
import collections
import glob
import os
import re

import ezdxf

# 配置図シート(内部配置図): 製番で D00x(受変電/制御盤)・G00x(分電盤)等。
_LAYOUT_GLOBS = ('図面データ_*D0*.DXF', '図面データ_*D0*.dxf',
                 '図面データ_*G0*.DXF', '図面データ_*G0*.dxf')

_X_GAP = 180.0      # この幅以上のX空白を板金箱(セクション)境界とみなす(盤間空白≈235-350>盤内間隔)
_X_PAD = 100.0      # 帯端のあそび
# 8サブ面モデル(箱体/扉ブロックINSERTを面の正)を使う。環境変数 BOX_FACE_MODEL=0 で従来の
# x帯+TB盤桁へ戻す(A/B用)。既定ON(茂泉様確定2026-12)。
_BOX_FACE_MODEL = (os.environ.get('BOX_FACE_MODEL', '1') != '0')

# 扉機器(表示灯/押ボタン/集合表示灯)を外形図(扉面図)で扉へ帰属させる(茂泉様確定2026-12-20)。
# 扉機器はスキマティック名(GL/OL/RL-NNN 等)と外形図名(SL-NNN 窓 等)が食い違うため、名前一致では
# 外形図の扉に乗らず、最寄りアンカー継承で『箱』へ落ちていた。外形図に配置された機器(=扉に確定)から
# 『回路→扉』マップを作り、スキマティックの扉型機器を回路番号で同じ扉へ割り当てる(箱→扉の訂正)。
# 箱機器(MCCB/52/43/86X/30X/CP/TB 等)は一切触らない=◎誤答ゼロ。外形図に扉機器が無い製番は
# マップ空=不変=回帰ゼロ。環境変数 DOOR_OUTLINE_ASSIGN=0 で従来(箱のまま)に戻せる(A/B用)。
_DOOR_OUTLINE_ASSIGN = (os.environ.get('DOOR_OUTLINE_ASSIGN', '1') != '0')
# 扉に付く操作者向け機器の型(表示灯・押ボタン・集合表示灯)。箱内機器は含めない。
_DOOR_TYPE_RE = re.compile(r'^(GL|OL|RL|PL|WL|SL|BL|YL|入|切|ON|OFF|PB|PBS|KHE)\d')


def _layout_paths(seiban_dir):
    out = []
    for g in _LAYOUT_GLOBS:
        out += glob.glob(os.path.join(seiban_dir, g))
    return sorted(set(out))


def _inner_layout_path(seiban_dir):
    """内部配置図=TB<盤桁>ストリップが最多の配置図シート(1枚)。外形図(D001/G001・TB無)を除く。
    TB<盤桁>が1枚も無ければ機器数最多の配置図を返す(別規約の製番用)。"""
    best = None
    best_tb = -1
    best_dev = -1
    for p in _layout_paths(seiban_dir):
        dev = _layout_devices(p)
        tb = sum(1 for s in dev if re.fullmatch(r'TB\d\d+', s))
        if tb > best_tb or (tb == best_tb and len(dev) > best_dev):
            best, best_tb, best_dev = p, tb, len(dev)
    return best


def _tb_cabinet(tbname):
    """TB名 → 盤桁(キャビネットID)。TB11/TB12→'1'、TB21→'2'。TBAL/TBC/LUG-TB・単桁TBは None。"""
    m = re.fullmatch(r'TB(\d)\d+', str(tbname))      # TB<盤><ストリップ> = 2桁以上
    return m.group(1) if m else None


def _sym_of(d):
    """INSERT属性 → build_sheet と同じ機器sym。操作SW(DEVICE='3')は入/切へ正規化する
    (CMNTJ='入'/'切' を優先、無ければ DEVICE2 ON→入 / OFF→切)。build_sheet(_SWITCH_DEV='3'・
    CMNTJ/ON/OFFで入/切命名)と一致させ、扉の押ボタン(入/切)が外形図の扉面区画・扉訂正
    (_DOOR_TYPE_RE)に乗り、採点側の '入<回路>'/'切<回路>' 参照と帰属が噛み合うようにする
    (茂泉様確定2026-12-21: panel_assignで入/切/計器をD001から扉へ帰属)。他機器は DEVICE+DEVICE1。"""
    dev = (d.get('DEVICE') or '').strip()
    no = str(d.get('DEVICE1') or '').strip()
    if dev == '3' and no:
        cm = (d.get('CMNTJ1') or d.get('CMNTJ') or '').strip()
        if cm in ('入', '切'):
            return cm + no
        d2 = (d.get('DEVICE2') or '').strip().upper()
        if d2 == 'ON':
            return '入' + no
        if d2 == 'OFF':
            return '切' + no
    return dev + no


# 盤帰属は機器本体のINSERTから取る(茂泉様確定2026-12)。分配表の行(回路番号・L2/L3/L4
# ラベル付)と接点の参照記号(CMNTに『接点』かつ購入CODE無し)は機器実体でないので盤識別に
# 使わない=本体優先。同じsymに本体と非本体が在れば本体の面を採る。本体が無いsym(純分岐等)
# は従来どおり非本体から継承=帰属を落とさない。PANEL_BODY_FIRST=0 で旧挙動(出現順先勝ち)。
_PANEL_BODY_FIRST = (os.environ.get('PANEL_BODY_FIRST', '1') != '0')


def _is_body(d):
    """INSERT属性が機器本体を表すか。分配表の行(回路番号・L2/L3/L4)と接点の参照記号
    (CMNTに『接点』かつ購入CODE無し)はFalse(盤識別に使わない)。他はTrue。"""
    if any(d.get(k) for k in ('L2', 'L3', 'L4')):
        return False
    cm = (d.get('CMNTJ1') or '') + (d.get('CMNTJ') or '')
    if '接点' in cm and not d.get('CODE'):
        return False
    return True


def _layout_devices(path):
    """配置図1枚の INSERT → {sym: (x,y)}。最初の出現を採る。sym は _sym_of(操作SWは入/切)。"""
    out = {}
    try:
        doc = ezdxf.readfile(path)
    except Exception:
        return out
    for ins in doc.modelspace().query('INSERT'):
        if not ins.attribs:
            continue
        d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
        dev = d.get('DEVICE', '')
        if not dev:
            continue
        try:
            pos = (ins.dxf.insert.x, ins.dxf.insert.y)
        except Exception:
            continue
        out.setdefault(_sym_of(d), pos)
    return out


# 箱体ブロック(内部配置図の一体箱体): InnerBox=箱内 / DoorBox=扉。各INSERT=1物理面。
# 茂泉様確定2026-12: 扉Nと箱内Nは同じ盤だが配線上は別扱い(扉⇔箱体にコネクタを噛ます事がある)
# ため別管理する。面IDは '箱N'/'扉N'(Nは図面内でx昇順)。
_BOX_RE = re.compile(r'(Inner|Door)Box', re.I)


def _box_width(name):
    """箱体ブロック名から幅(mm)を取る。例 'InnerBox1_60020007575...'→600 / 'DoorBox2_7002000-DL350'→700。
    取れなければ既定600。"""
    m = re.search(r'Box\d+[_-]?(\d{3,4})\d{3,}', str(name))
    if m:
        w = m.group(1)
        return float(w[:3]) if len(w) >= 3 else 600.0
    return 600.0


# 扉面を矩形ブロックでなく「扉面機器配置有効エリア」テキストで区画する製番用(茂泉様確定2026-12:
# 幅は箱体幅準拠=テキスト位置±_DOOR_HALF)。DoorBoxブロックが在る製番ではそちらを優先。
_DOOR_AREA_RE = re.compile(r'扉面機器配置')
_DOOR_HALF = 400.0


def _box_faces(seiban_dir):
    """全配置図の箱体INSERT(InnerBox/DoorBox)を面として返す。扉はDoorBoxが無ければ
    『扉面機器配置有効エリア』テキストで区画(幅=±_DOOR_HALF)。SideBox等は面にしない。
    戻り: {'faces': [(drawing, x0, x1, kind, fid)], 'has_box': bool}。
      kind='箱'|'扉'、fid='箱N'|'扉N'(種別ごとに図面内x昇順でN=1..)。"""
    raw = []        # (drawing, x0, x1, kind)
    door_text = []  # (drawing, x)  扉面エリアのテキスト位置
    for p in _layout_paths(seiban_dir):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        base = os.path.basename(p)
        msp = doc.modelspace()
        for ins in msp.query('INSERT'):
            m = _BOX_RE.search(ins.dxf.name or '')
            if not m:
                continue
            kind = '扉' if m.group(1).lower() == 'door' else '箱'
            try:
                x = float(ins.dxf.insert.x)
            except Exception:
                continue
            w = _box_width(ins.dxf.name)
            raw.append((base, x, x + w, kind))
        for e in msp:
            if e.dxftype() not in ('TEXT', 'MTEXT'):
                continue
            try:
                t = e.plain_text() if e.dxftype() == 'MTEXT' else e.dxf.text
            except Exception:
                t = ''
            if not _DOOR_AREA_RE.search(t or ''):
                continue
            try:
                door_text.append((base, float(e.dxf.insert.x)))
            except Exception:
                pass
    # DoorBoxブロックが1つも無ければ、扉面エリアのテキストを扉面として採る(幅=±_DOOR_HALF)。
    if not any(r[3] == '扉' for r in raw):
        for base, x in door_text:
            raw.append((base, x - _DOOR_HALF, x + _DOOR_HALF, '扉'))
    # 種別ごとに(図面,x)昇順で番号付け。箱N/扉Nはx昇順で同じ物理盤順に対応。
    faces = []
    for kind in ('箱', '扉'):
        ks = sorted([r for r in raw if r[3] == kind], key=lambda r: (r[0], r[1]))
        for n, (base, x0, x1, _k) in enumerate(ks, 1):
            faces.append((base, x0, x1, kind, f'{kind}{n}'))
    return {'faces': faces, 'has_box': bool(faces)}


def _bands(xs):
    """X座標列 → 帯[(x0,x1)]。_X_GAP 以上の空白で切る。"""
    xs = sorted(xs)
    if not xs:
        return []
    bands = []
    start = prev = xs[0]
    for x in xs[1:]:
        if x - prev > _X_GAP:
            bands.append((start, prev))
            start = x
        prev = x
    bands.append((start, prev))
    return bands


def build_panel_model(seiban_dir):
    """内部配置図から盤モデルを作る。
    戻り: {
      'placed': {sym: cabinet},        # 配置図に置かれた機器 → 盤ID(盤桁 or 帯番号)
      'bands':  [(x0,x1,cabinet)],     # 板金箱(帯)とその盤ID
      'has_layout': bool,
    }
    盤IDは、帯内にTB<盤>があればその盤桁(正準)、無ければ帯の連番('b1','b2'…)。

    【8サブ面モデル(茂泉様確定2026-12)】配置図に箱体ブロック(InnerBox/DoorBox)が在れば、
    各箱体INSERT=1物理面(箱N/扉N)とし、機器をx位置が属する箱体の面へ割当てる(TB盤桁の畳みは
    使わない=4面を2盤に畳む誤りを解消)。扉N・箱内Nは別管理。箱体が無い製番は従来のx帯+TB盤桁。
    """
    box = _box_faces(seiban_dir) if _BOX_FACE_MODEL else {'has_box': False}
    if box['has_box']:
        placed = {}
        bands_out = [(x0, x1, fid) for (base, x0, x1, kind, fid) in box['faces']]
        # 面を図面別に索引(機器は自分の在る図面の箱体でのみ判定)
        by_draw = {}
        for base, x0, x1, kind, fid in box['faces']:
            by_draw.setdefault(base, []).append((x0, x1, fid))
        # 箱N↔扉N の対応(同一物理盤・別管理): x昇順Nで対にする
        pairs = {}
        bx = [f for f in box['faces'] if f[3] == '箱']
        dr = [f for f in box['faces'] if f[3] == '扉']
        for b, d in zip(bx, dr):
            pairs[b[4]] = d[4]
            pairs[d[4]] = b[4]
        for p in _layout_paths(seiban_dir):
            base = os.path.basename(p)
            if base not in by_draw:
                continue
            dev = _layout_devices(p)
            for sym, (x, y) in dev.items():
                for (x0, x1, fid) in by_draw[base]:
                    if x0 - _X_PAD <= x <= x1 + _X_PAD:
                        placed.setdefault(sym, fid)
                        break
        return {'placed': placed, 'bands': bands_out, 'has_layout': True,
                'box_model': True, 'pairs': pairs}
    p = _inner_layout_path(seiban_dir)
    placed = {}
    bands_out = []
    for _one in ([p] if p else []):
        dev = _layout_devices(p)
        if not dev:
            continue
        bands = _bands([xy[0] for xy in dev.values()])
        # 各帯の盤桁 = 帯内TBの盤桁(多数決)。無ければ None。
        band_cab = []
        for (x0, x1) in bands:
            cabs = {}
            for sym, (x, y) in dev.items():
                if x0 - _X_PAD <= x <= x1 + _X_PAD and sym.startswith('TB'):
                    c = _tb_cabinet(sym)
                    if c:
                        cabs[c] = cabs.get(c, 0) + 1
            cab = max(cabs, key=cabs.get) if cabs else None
            band_cab.append(cab)
        # 盤桁が取れない帯は帯連番でフォールバック(同一製番内で一意)
        for bi, ((x0, x1), cab) in enumerate(zip(bands, band_cab), 1):
            cid = cab if cab else f'{os.path.basename(p)}#b{bi}'
            bands_out.append((x0, x1, cid))
        # 機器を帯→盤IDへ
        def _band_cab(x):
            for (x0, x1), cab in zip(bands, band_cab):
                if x0 - _X_PAD <= x <= x1 + _X_PAD:
                    return cab, (x0, x1)
            return None, None
        for sym, (x, y) in dev.items():
            cab, bnd = _band_cab(x)
            if cab:
                placed[sym] = cab
            elif bnd is not None:
                placed.setdefault(sym, f'{os.path.basename(p)}#{round(bnd[0])}')
    return {'placed': placed, 'bands': bands_out, 'has_layout': bool(p)}


_SCHEM_GLOBS = ('図面データ_*F0*.DXF', '図面データ_*F0*.dxf',
                '図面データ_*H0*.DXF', '図面データ_*H0*.dxf')


def _schem_paths(seiban_dir):
    out = []
    for g in _SCHEM_GLOBS:
        out += glob.glob(os.path.join(seiban_dir, g))
    return sorted(set(out))


def _nsym(dev, no):
    return f'{dev}{no}'


def _outline_door_map(placed):
    """外形図(扉面図)で『扉』に配置された機器から 回路番号→扉 を作る。
    外形図の機器(SL-NNN窓・OL/GL-NNN・押ボタン等)は末尾3桁が回路番号。多数決で回路→扉を決める。"""
    c2d = collections.defaultdict(collections.Counter)
    for sym, face in placed.items():
        if not str(face).startswith('扉'):
            continue
        m = re.search(r'(\d{3})$', str(sym))
        if m:
            c2d[m.group(1)][face] += 1
    return {c: cn.most_common(1)[0][0] for c, cn in c2d.items()}


def _apply_outline_door(out, placed):
    """スキマティックの扉型機器(表示灯/押ボタン/集合表示灯)を、外形図の回路→扉マップで扉へ訂正する。
    箱機器は触らない。マップに無い回路・扉型でない機器は不変=◎誤答ゼロ/回帰ゼロ。"""
    if not _DOOR_OUTLINE_ASSIGN:
        return out
    c2d = _outline_door_map(placed)
    if not c2d:
        return out
    for sym in list(out.keys()):
        if not _DOOR_TYPE_RE.match(str(sym)):
            continue
        m = re.search(r'(\d{3})$', str(sym))
        if m and m.group(1) in c2d:
            out[sym] = c2d[m.group(1)]
    return out


def device_panel(seiban_dir):
    """全機器 → 盤ID の確実な帰属(茂泉様確定の方針)。
      1. 内部配置図に置かれた機器 → 板金箱(帯)の盤桁(build_panel_model)。
      2. 配置図に置かれない機器(分電盤の分岐遮断器等) → 同一スキマティックシート上の
         【最寄りTB<盤桁>(負荷側TB)】の盤を継承する(茂泉様確定(a))。TB名が盤を符号化。
    戻り: {sym: cabinet}。盤を決められない機器は入れない(推測しない=◎誤答ゼロ)。
    """
    model = build_panel_model(seiban_dir)
    out = dict(model['placed'])
    box_model = model.get('box_model')
    if box_model:
        # 【8サブ面モデル】配置図で面(箱N/扉N)が確定済み。スキマティックのみに在る機器は、
        # 同一シート上の最寄り『配置済み機器』の面を継承(TB等・面確定済みのものを基準)。
        placed = model['placed']
        # 全シートの未確定機器を本体/非本体フラグ付きで収集し、本体を先に確定する
        # (同じsymに本体<箱3の主幹>と非本体<箱1の分岐回路番号/接点参照>が在る衝突で、
        #  本体の面を採る。本体の無いsymは非本体から継承=帰属を落とさない)。
        pending = []      # (is_body, sym, fid)  nearest-anchorで解決済みの面
        for p in _schem_paths(seiban_dir):
            try:
                doc = ezdxf.readfile(p)
            except Exception:
                continue
            anchor = []       # (x, y, fid)  面確定済み機器の位置
            devpos = []       # (sym, x, y, is_body)  未確定機器
            for ins in doc.modelspace().query('INSERT'):
                if not ins.attribs:
                    continue
                d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
                dev = d.get('DEVICE', '')
                if not dev:
                    continue
                sym = _sym_of(d)
                try:
                    x, y = ins.dxf.insert.x, ins.dxf.insert.y
                except Exception:
                    continue
                if sym in placed:
                    anchor.append((x, y, placed[sym]))
                else:
                    devpos.append((sym, x, y, _is_body(d)))
            if not anchor:
                continue
            for sym, x, y, is_body in devpos:
                best = min(anchor, key=lambda t: (t[0] - x) ** 2 + (t[1] - y) ** 2)
                pending.append((is_body, sym, best[2]))
        # 本体を先に(安定ソート: 本体=0,非本体=1)。PANEL_BODY_FIRST=0 で旧挙動(出現順)。
        order = sorted(pending, key=lambda t: 0 if t[0] else 1) if _PANEL_BODY_FIRST else pending
        for is_body, sym, fid in order:
            if sym in out:
                continue
            out[sym] = fid
        return _apply_outline_door(out, model['placed'])
    # 配置図に実在する盤のみ有効(TB51 等=端子台番号で盤でない盤桁を弾く=◎誤答ゼロ)。
    valid = set(str(c) for c in model['placed'].values()) or None
    # スキマティック各シートで TB<盤桁> 位置を集め、未帰属機器を最寄りTBの盤へ
    for p in _schem_paths(seiban_dir):
        try:
            doc = ezdxf.readfile(p)
        except Exception:
            continue
        tbpos = []        # (x, y, cabinet)
        devpos = []       # (sym, x, y)
        for ins in doc.modelspace().query('INSERT'):
            if not ins.attribs:
                continue
            d = {a.dxf.tag: (a.dxf.text or '').strip() for a in ins.attribs}
            dev = d.get('DEVICE', '')
            if not dev:
                continue
            no = str(d.get('DEVICE1', ''))
            try:
                x, y = ins.dxf.insert.x, ins.dxf.insert.y
            except Exception:
                continue
            cab = _tb_cabinet(dev + no) if dev.startswith('TB') else None
            if cab and (valid is None or cab in valid):
                tbpos.append((x, y, cab))
            else:
                devpos.append((_sym_of(d), x, y))
        if not tbpos:
            continue
        for sym, x, y in devpos:
            if sym in out:
                continue
            # 最寄りTB<盤桁>の盤を継承(同一シート内)
            best = min(tbpos, key=lambda t: (t[0] - x) ** 2 + (t[1] - y) ** 2)
            out[sym] = best[2]
    return _apply_outline_door(out, model['placed'])


if __name__ == '__main__':
    import sys
    sd = sys.argv[1]
    if len(sys.argv) > 2 and sys.argv[2] == 'full':
        dp = device_panel(sd)
        from collections import Counter
        print('機器→盤 総数:', len(dp), ' 盤別:', dict(Counter(dp.values())))
        raise SystemExit
    m = build_panel_model(sd)
    print('has_layout', m['has_layout'], 'bands', len(m['bands']), 'placed', len(m['placed']))
    from collections import Counter
    c = Counter(m['placed'].values())
    print('盤別機器数:', dict(c))
