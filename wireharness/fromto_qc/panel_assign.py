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
import glob
import os
import re

import ezdxf

# 配置図シート(内部配置図): 製番で D00x(受変電/制御盤)・G00x(分電盤)等。
_LAYOUT_GLOBS = ('図面データ_*D0*.DXF', '図面データ_*D0*.dxf',
                 '図面データ_*G0*.DXF', '図面データ_*G0*.dxf')

_X_GAP = 180.0      # この幅以上のX空白を板金箱(セクション)境界とみなす(盤間空白≈235-350>盤内間隔)
_X_PAD = 100.0      # 帯端のあそび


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


def _layout_devices(path):
    """配置図1枚の INSERT → {sym(DEVICE+DEVICE1): (x,y)}。最初の出現を採る。"""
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
        no = str(d.get('DEVICE1', ''))
        try:
            pos = (ins.dxf.insert.x, ins.dxf.insert.y)
        except Exception:
            continue
        out.setdefault(dev + no, pos)
    return out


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
    """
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


def device_panel(seiban_dir):
    """全機器 → 盤ID の確実な帰属(茂泉様確定の方針)。
      1. 内部配置図に置かれた機器 → 板金箱(帯)の盤桁(build_panel_model)。
      2. 配置図に置かれない機器(分電盤の分岐遮断器等) → 同一スキマティックシート上の
         【最寄りTB<盤桁>(負荷側TB)】の盤を継承する(茂泉様確定(a))。TB名が盤を符号化。
    戻り: {sym: cabinet}。盤を決められない機器は入れない(推測しない=◎誤答ゼロ)。
    """
    model = build_panel_model(seiban_dir)
    out = dict(model['placed'])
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
                devpos.append((_nsym(dev, no), x, y))
        if not tbpos:
            continue
        for sym, x, y in devpos:
            if sym in out:
                continue
            # 最寄りTB<盤桁>の盤を継承(同一シート内)
            best = min(tbpos, key=lambda t: (t[0] - x) ** 2 + (t[1] - y) ** 2)
            out[sym] = best[2]
    return out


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
