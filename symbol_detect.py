# -*- coding: utf-8 -*-
"""記号認識(テンプレートマッチング)による図面の機器記号 検出・着色。

重要: これは advisory 機能です。
 - 積算額・コード選定には一切関与しません(選定エンジン不変=回帰ゼロ)。
 - 確認ビューアで「どこに何の記号があるか」の当たり付けに使うだけ。
 - OpenCV(cv2)が無い環境では無効化され、例外を出さずに空を返します(本番を壊さない)。

記号の境界ルール(JIS/JEM規格で裏取り):
 記号本体(glyph)=接点/丸/箱/コイル。接続線(リード・配線)は記号ではない。
 → 着色はglyphのみ。貫通配線・母線はモルフォロジーで除外して黒のまま残す。
"""
import os, json

_HERE = os.path.dirname(os.path.abspath(__file__))
_TPL_DIR = os.path.join(_HERE, 'symbol_templates')
_CACHE = {}       # {set名: {cfg,tpls}}  ロード済みテンプレート
_SETS_DIR = os.path.join(_TPL_DIR, 'sets')   # 設計事務所/案件ごとの校正セット置き場

# 設計事務所によって記号のスタイル・寸法が異なる(実証: 安井建築=箱形/大, 松田平田=スイッチ形/小)。
# ルート(symbol_templates/)が既定セット。sets/<名前>/ に案件別の校正セットを置ける(two-layer構成)。


def _set_dir(tset=None):
    if tset:
        d = os.path.join(_SETS_DIR, tset)
        if os.path.isfile(os.path.join(d, 'config.json')):
            return d
    return _TPL_DIR


def list_sets():
    """利用可能な校正セット名の一覧(既定セットは 'default')。"""
    sets = ['default']
    try:
        if os.path.isdir(_SETS_DIR):
            for n in sorted(os.listdir(_SETS_DIR)):
                if os.path.isfile(os.path.join(_SETS_DIR, n, 'config.json')):
                    sets.append(n)
    except Exception:
        pass
    return sets


def available(tset=None):
    """cv2/numpy と設定が揃っていれば True。"""
    try:
        import cv2, numpy  # noqa
    except Exception:
        return False
    d = _set_dir(tset)
    return os.path.isdir(d) and os.path.isfile(os.path.join(d, 'config.json'))


def _load(tset=None):
    key = tset or '_default'
    if key in _CACHE:
        return _CACHE[key]
    import cv2, numpy as np
    d = _set_dir(tset)
    cfg = json.load(open(os.path.join(d, 'config.json'), encoding='utf-8'))
    tpls = {}
    for dev, c in cfg['devices'].items():
        im = cv2.imread(os.path.join(d, c['file']))
        if im is None:
            continue
        g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
        tpls[dev] = {'g': g, 'color': tuple(c['color']), 'th': float(c['th']),
                     'name': c.get('name', dev), 'jis': c.get('jis', '')}
    entry = {'cfg': cfg, 'tpls': tpls}
    _CACHE[key] = entry
    return entry


def _nms(boxes, scores, iou=0.35):
    import numpy as np
    if not boxes:
        return []
    b = np.array(boxes, float); s = np.array(scores)
    x1, y1, x2, y2 = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    a = (x2 - x1) * (y2 - y1); order = s.argsort()[::-1]; keep = []
    while order.size:
        i = order[0]; keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]]); yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]]); yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0, xx2 - xx1); h = np.maximum(0, yy2 - yy1); inter = w * h
        ov = inter / (a[i] + a[order[1:]] - inter + 1e-9)
        order = order[1:][ov < iou]
    return keep


def _circle_in_box(gray, box, pad=0.15):
    """boxの中に実際に円(リング)が在るかをHoughCirclesで幾何検証する。
    小円記号(CT/ZCT/計器)はテンプレ低分散でTM_CCOEFF_NORMEDがテキスト/ハッチングにも
    高スコアを乱発する(過検出)。『円が無い=偽検出』として棄却するための後段フィルタ。
    戻り: 円が見つかれば True。失敗/例外時は True(fail-open=実検出を落とさない)。"""
    try:
        import cv2, numpy as np
        x1, y1, x2, y2 = box
        w = x2 - x1; h = y2 - y1
        if w < 6 or h < 6:
            return True
        px = int(w * pad); py = int(h * pad)
        X1 = max(0, x1 - px); Y1 = max(0, y1 - py)
        X2 = min(gray.shape[1], x2 + px); Y2 = min(gray.shape[0], y2 + py)
        sub = gray[Y1:Y2, X1:X2]
        if sub.size == 0:
            return True
        sub = cv2.GaussianBlur(sub, (3, 3), 0)
        mn = min(sub.shape[:2])
        rmin = max(3, int(mn * 0.18)); rmax = max(rmin + 2, int(mn * 0.62))
        circ = cv2.HoughCircles(sub, cv2.HOUGH_GRADIENT, dp=1.2, minDist=max(6, mn // 2),
                                param1=110, param2=18, minRadius=rmin, maxRadius=rmax)
        return circ is not None and len(circ[0]) >= 1
    except Exception:
        return True


def _detect_raw(gray, tset=None):
    """全機種をマッチングし、グローバルNMS後の検出リストを返す。
    cfgの devices[dev]['verify']=='circle' の機種は、NMS後にHoughCirclesで
    『実際に円が在るか』を検証し、無いものを棄却(小円の過検出対策)。
    verify未指定の機種は従来どおり(既存セット不変=回帰ゼロ)。"""
    import cv2, numpy as np
    c = _load(tset); cfg = c['cfg']; tpls = c['tpls']
    cfgdevs = cfg.get('devices', {})
    scales = cfg.get('scales', [0.85, 1.0, 1.16])
    allb, alls, alld = [], [], []
    H, W = gray.shape[:2]
    for dev, t in tpls.items():
        tg = t['g']; th = t['th']
        for s in scales:
            tt = cv2.resize(tg, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            h, w = tt.shape[:2]
            if h >= H or w >= W:
                continue
            r = cv2.matchTemplate(gray, tt, cv2.TM_CCOEFF_NORMED)
            ys, xs = np.where(r >= th)
            for x, y in zip(xs, ys):
                allb.append([int(x), int(y), int(x + w), int(y + h)])
                alls.append(float(r[y, x])); alld.append(dev)
    keep = _nms(allb, alls, cfg.get('nms_iou', 0.35))
    out = []
    for i in keep:
        dev = alld[i]; box = allb[i]
        if cfgdevs.get(dev, {}).get('verify') == 'circle' and not _circle_in_box(gray, box):
            continue   # 円が無い=偽検出として棄却
        out.append({'dev': dev, 'box': box, 'score': alls[i]})
    return out


def _color_glyph(out_img, gray, x1, y1, x2, y2, color, shape='box'):
    """記号を着色。shape で記号の形に応じて配線の扱いを変える(古川電気の基本記号形状に合わせる)。
      shape='box'  … 四角い箱(VCB/VT/VCT/SC/SR/LBS/VMC/OCR 等)。箱の辺は残し、箱を貫通する母線だけ除去。
      shape='circle'… 丸記号(TR二重丸/ZCT/CT/計器 等)。丸には長い直線が無いので、長い縦横直線=配線とみなし
                       **全除去**し、曲線のリング(丸)だけを着色する。→ 二重丸が重ならないTRでも母線を赤く塗らない。
    判定の基礎(box): 縦配線=上下マージンにinkがある列、横配線=左右マージンにinkがある行の長い直線に限る。"""
    import cv2, numpy as np
    m = 7
    yy1 = max(0, y1 - m); xx1 = max(0, x1 - m)
    yy2 = min(gray.shape[0], y2 + m); xx2 = min(gray.shape[1], x2 + m)
    roi = gray[yy1:yy2, xx1:xx2]
    ink = (roi < 150).astype('uint8') * 255
    H, W = ink.shape
    bh = y2 - y1; bw = x2 - x1
    mt = max(1, min(m, H // 2)); mw = max(1, min(m, W // 2))
    # 長い直線(縦/横)を検出(箱の辺も配線もここでは拾う)
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(6, int(bh * 0.5))))
    vl = cv2.morphologyEx(ink, cv2.MORPH_OPEN, vk)
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(6, int(bw * 0.5)), 1))
    hl = cv2.morphologyEx(ink, cv2.MORPH_OPEN, hk)
    if shape == 'circle':
        # 丸記号には長い直線が無い → 検出した縦横の長い直線は全て配線(母線/リード)として除去。
        # 残る曲線=リング(丸)だけを着色する。中心核が配線で消えても丸は残るので矩形内を採用。
        wires = cv2.bitwise_or(vl, hl)
        sym = cv2.subtract(ink, wires)
        mask = np.zeros_like(sym)
        mask[m:m + bh, m:m + bw] = sym[m:m + bh, m:m + bw]
        mask = cv2.dilate(mask, np.ones((2, 2), 'uint8'))
        out_img[yy1:yy2, xx1:xx2][mask > 0] = color
        return
    # 貫通母線(箱を突き抜ける線=上下両方 or 左右両方のマージンにinkがある)だけ除去。
    # 片側だけ(リード線)や箱の辺(マージンに達しない)は残す→四角い箱は全辺着色される。
    wire_cols = ink[0:mt, :].any(axis=0) & ink[H - mt:H, :].any(axis=0)
    wire_rows = ink[:, 0:mw].any(axis=1) & ink[:, W - mw:W].any(axis=1)
    vmask = np.zeros_like(ink); vmask[:, wire_cols] = 255
    hmask = np.zeros_like(ink); hmask[wire_rows, :] = 255
    wires = cv2.bitwise_or(cv2.bitwise_and(vl, vmask), cv2.bitwise_and(hl, hmask))
    sym = cv2.subtract(ink, wires)
    # 箱の中心核に連結したink(=箱の全辺＋中身)を着色。テンプレ枠が実際の箱よりわずかに狭くても、
    # 連結成分で辿るので右辺等のはみ出しも塗れる。連結しない隣接記号/配線は塗らない。
    num, lab = cv2.connectedComponents(sym, connectivity=8)
    cy1 = m + 1; cy2 = max(cy1 + 1, m + bh - 1); cx1 = m + 1; cx2 = max(cx1 + 1, m + bw - 1)
    core = lab[cy1:cy2, cx1:cx2]
    keep = [int(v) for v in np.unique(core) if v != 0]
    if keep:
        mask = np.isin(lab, keep).astype('uint8') * 255
    else:   # フォールバック: 従来の矩形内
        mask = np.zeros_like(sym); mask[m:m + bh, m:m + bw] = sym[m:m + bh, m:m + bw]
    mask = cv2.dilate(mask, np.ones((2, 2), 'uint8'))
    out_img[yy1:yy2, xx1:xx2][mask > 0] = color


_CIRCLE_DEVS = {'TR', 'OP_TR', 'OPTR', 'ZCT', 'CT', 'METER_V', 'METER_A', 'METER'}


def _dev_shape(dev, cfg_dev=None):
    """機器記号の形(circle/box)。config で shape 指定があれば優先、無ければ機種名で推定。"""
    if cfg_dev and cfg_dev.get('shape'):
        return cfg_dev['shape']
    return 'circle' if str(dev).upper() in _CIRCLE_DEVS else 'box'


def detect(png_bytes, tset=None):
    """検出結果のリストを返す。advisory。失敗時は []。
    各要素: {dev,name,jis,x,y,w,h,score,color:[r,g,b]} (x,y,w,hは画像px)。"""
    if not available(tset):
        return []
    try:
        import cv2, numpy as np
        arr = np.frombuffer(png_bytes, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return []
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        c = _load(tset); tpls = c['tpls']
        res = []
        for d in _detect_raw(gray, tset):
            t = tpls[d['dev']]; b = d['box']; bgr = t['color']
            res.append({'dev': d['dev'], 'name': t['name'], 'jis': t['jis'],
                        'x': b[0], 'y': b[1], 'w': b[2] - b[0], 'h': b[3] - b[1],
                        'score': round(d['score'], 3),
                        'color': [bgr[2], bgr[1], bgr[0]]})  # RGB
        return res
    except Exception:
        return []


def colorize(png_bytes, tset=None):
    """記号だけを機器別色で着色したPNGバイト列と、機種別検出数を返す。
    戻り値: (png_bytes or None, counts dict)。失敗時は (None, {})。advisory。"""
    if not available(tset):
        return None, {}
    try:
        import cv2, numpy as np
        arr = np.frombuffer(png_bytes, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return None, {}
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        out = img.copy()
        c = _load(tset); tpls = c['tpls']; cfgdevs = c['cfg'].get('devices', {})
        counts = {}
        for d in _detect_raw(gray, tset):
            t = tpls[d['dev']]; b = d['box']
            shp = _dev_shape(d['dev'], cfgdevs.get(d['dev']))
            _color_glyph(out, gray, b[0], b[1], b[2], b[3], t['color'], shp)
            counts[t['name']] = counts.get(t['name'], 0) + 1
        ok, buf = cv2.imencode('.png', out)
        if not ok:
            return None, counts
        return buf.tobytes(), counts
    except Exception:
        return None, {}


def best_set(png_bytes, hi_th=0.85):
    """複数セットのうち、この図面に最も合うセット名を返す(自動校正)。
    設計事務所で記号スタイルが違うため、どのセットが合うかを選ぶ。
    判定は『検出数』でなく『高信頼検出数(スコア>=hi_th)』で行う
    (方針: 数が多い=良い ではない。別スタイルのテンプレは低スコアで誤検出が増えるだけ)。"""
    if not available():
        return 'default'
    try:
        best, bn = -1, 'default'
        for s in list_sets():
            tset = None if s == 'default' else s
            det = detect(png_bytes, tset)
            hi = sum(1 for d in det if d.get('score', 0) >= hi_th)
            if hi > best:
                best, bn = hi, s
        return bn
    except Exception:
        return 'default'


def pick_set_box(grays, box_scale=0.5, strong_th=0.6):
    """【ロバストなセット選定】複数倍率の図面グレー画像(grays)に対し、各セットの『箱記号テンプレ』
    (TR/VCB/LBS/VT/VCT/SC/SR/VCS/DS)が強く当たる種類数で選ぶ。
    単一TRスコア(quick_set)だと別事務所のTRが偶然高く当たり誤選択する(実測: E-003でaxsを誤選択→
    CH×31の過検出・HV位置ゼロ。正しいsekisuiは箱記号7種が当たる)。箱記号が複数種当たるセット=
    その図面の設計事務所フォーマット、という決定的な判別。
    高速化: box_scale で画像・テンプレを等倍縮小して照合(大画像のmatchTemplateを約4倍速に・選定用途は
    画素精度不要)。戻り: (set名, strong種類数, スコア和)。grays空/cv2無しは ('default',0,0.0)。"""
    if not available() or not grays:
        return ('default', 0, 0.0)
    try:
        import cv2
        BOX = ('TR', 'VCB', 'LBS', 'VT', 'VCT', 'SC', 'SR', 'VCS', 'DS')
        gs = []
        for g in grays:
            gs.append(cv2.resize(g, None, fx=box_scale, fy=box_scale, interpolation=cv2.INTER_AREA) if box_scale != 1.0 else g)
        best = ('default', -1, -1.0)
        for s in list_sets():
            ts = None if s == 'default' else s
            try:
                tpls = _load(ts)['tpls']
            except Exception:
                continue
            strong = 0; ssum = 0.0
            for k in BOX:
                if k not in tpls:
                    continue
                tg = tpls[k]['g']
                if box_scale != 1.0:
                    tg = cv2.resize(tg, None, fx=box_scale, fy=box_scale, interpolation=cv2.INTER_AREA)
                mx = 0.0
                for g in gs:
                    if tg.shape[0] < g.shape[0] and tg.shape[1] < g.shape[1]:
                        mx = max(mx, float(cv2.matchTemplate(g, tg, cv2.TM_CCOEFF_NORMED).max()))
                if mx >= strong_th:
                    strong += 1
                ssum += mx
            if (strong, ssum) > (best[1], best[2]):
                best = (s, strong, ssum)
        return best
    except Exception:
        return ('default', 0, 0.0)


def quick_set(png_bytes, scales=(0.85, 0.92, 1.0, 1.08, 1.15)):
    """best_set の高速版: 各セットの代表テンプレ(TR優先・無ければ最初の1種)だけを数スケール照合し、
    最も高いスコアのセット名とスコアを返す。多ページ走査で「どのページが受変電単線図か/どのセットか」を
    安く当てるために使う(全機種を回す best_set/detect は重いため)。戻り: (set名, best_score)。"""
    if not available():
        return 'default', 0.0
    try:
        import cv2, numpy as np
        arr = np.frombuffer(png_bytes, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return 'default', 0.0
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY); H, W = g.shape
        best = ('default', 0.0)
        for s in list_sets():
            tset = None if s == 'default' else s
            try:
                c = _load(tset)
            except Exception:
                continue
            tpls = c['tpls']
            rep = tpls.get('TR') or (next(iter(tpls.values())) if tpls else None)
            if not rep:
                continue
            tg = rep['g']; sc = 0.0
            for scale in scales:
                tt = cv2.resize(tg, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                if tt.shape[0] >= H or tt.shape[1] >= W:
                    continue
                sc = max(sc, float(cv2.matchTemplate(g, tt, cv2.TM_CCOEFF_NORMED).max()))
            if sc > best[1]:
                best = (s, sc)
        return best
    except Exception:
        return 'default', 0.0


def auto_colorize(png_bytes):
    """最適セットを自動選択して着色する。戻り値: (png or None, counts, set名)。advisory。"""
    s = best_set(png_bytes)
    tset = None if s == 'default' else s
    png, counts = colorize(png_bytes, tset)
    return png, counts, s
